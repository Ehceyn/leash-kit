"""The limits of a grant: what one call costs against each limit, and the running totals.

Totals are kept in millionths as whole numbers, so that adding amounts such as
0.10 and 0.20 never drifts. Periods follow the UTC clock: a daily limit starts
again at 00:00 UTC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Union

from .canonical import canonicalize, format_micros, sha256, to_micros
from .errors import LeashError
from .policy import lookup, pattern_matches
from .util import window_key

__all__ = ["describe_limit", "limit_id"]

_COUNTER_ID = re.compile(r"[0-9a-f]{16}")
_USED = re.compile(r"[0-9]{1,40}")
_ONE = 1_000_000

_PERIOD_WORDS = {
    "minute": "per minute",
    "hour": "per hour",
    "day": "per day (UTC)",
    "month": "per month (UTC)",
    "grant": "over the life of the grant",
}


def limit_id(limit: dict[str, Any]) -> str:
    """The name a limit's running total is kept under.

    It depends on what the limit measures (which actions, over which period,
    counting calls or adding up an argument) and not on ``max``, so raising or
    lowering a limit keeps the total so far.
    """
    action = sorted(set(limit["action"]), key=lambda name: name.encode("utf-16-be"))
    return sha256(canonicalize({"action": action, "per": limit["per"], "sum": limit.get("sum")}))[:16]


def describe_limit(limit: dict[str, Any]) -> str:
    """A limit in words: "at most 100 actions per day (UTC)"."""
    everything = "*" in limit["action"]
    names = ", ".join('"%s"' % pattern for pattern in limit["action"])
    period = _PERIOD_WORDS[limit["per"]]
    maximum = format_micros(to_micros(limit["max"]) or 0)
    total = limit.get("sum")
    if total is None:
        actions = "action" if maximum == "1" else "actions"
        if everything:
            return "at most %s %s %s" % (maximum, actions, period)
        return "at most %s %s matching %s %s" % (maximum, actions, names, period)
    if everything:
        return 'a total "%s" of at most %s %s' % (total, maximum, period)
    return 'a total "%s" of at most %s %s for actions matching %s' % (total, maximum, period, names)


@dataclass(frozen=True)
class Charge:
    """What one call adds to one limit."""

    #: The position of the limit in the grant, counting from 1.
    limit: int
    id: str
    window: str
    #: In millionths.
    add: int
    #: In millionths.
    max: int


@dataclass(frozen=True)
class Unmeasurable:
    """A call that a limit cannot measure. It is refused."""

    limit: int
    message: str


def plan_charges(
    limits: list[dict[str, Any]], action: str, args: dict[str, Any], time: str
) -> Union[list[Charge], Unmeasurable]:
    """Works out what a call adds to each limit that covers it.

    A limit that adds up an argument needs that argument to be a number that
    is zero or more. If it is missing, negative or not a number the call
    cannot be measured, and the answer says so; the call is then refused.
    """
    charges: dict[str, Charge] = {}
    for index, limit in enumerate(limits):
        if not any(pattern_matches(pattern, action) for pattern in limit["action"]):
            continue
        position = index + 1
        add = _ONE
        total = limit.get("sum")
        if total is not None:
            found, value = lookup(args, total)
            micros = to_micros(value) if found else None
            if micros is None:
                return Unmeasurable(
                    position,
                    'Limit %d of the grant adds up "%s", which must be a number that is zero or more. '
                    "It is missing or not such a number, so the call was refused." % (position, total),
                )
            add = micros
        maximum = to_micros(limit["max"]) or 0
        identity = limit_id(limit)
        same = charges.get(identity)
        # Two limits that measure the same thing share one total. The stricter one decides.
        if same is None or maximum < same.max:
            charges[identity] = Charge(position, identity, window_key(limit["per"], time), add, maximum)
    return list(charges.values())


#: The running totals of one grant, as stored: for each limit, the period it is in and what was used in it.
Counters = dict[str, dict[str, str]]


def read_counters(value: Any) -> Counters:
    """Reads the stored totals. Raises if the store returned something else."""
    if value is None:
        return {}
    counters = value.get("counters") if isinstance(value, dict) else None
    if not isinstance(counters, dict):
        raise LeashError("store", "the stored usage of a grant is not in the expected form")
    result: Counters = {}
    for identity, counter in counters.items():
        if (
            not isinstance(identity, str)
            or _COUNTER_ID.fullmatch(identity) is None
            or not isinstance(counter, dict)
            or not isinstance(counter.get("window"), str)
            or not isinstance(counter.get("used"), str)
            or _USED.fullmatch(counter["used"]) is None
        ):
            raise LeashError("store", "the stored usage of a grant is not in the expected form")
        result[identity] = {"window": counter["window"], "used": counter["used"]}
    return result


def used_in(counters: Counters, identity: str, window: str) -> int:
    """What has been used of a limit in a period, in millionths."""
    counter = counters.get(identity)
    return int(counter["used"]) if counter is not None and counter["window"] == window else 0


def first_exceeded(counters: Counters, charges: list[Charge]) -> Optional[tuple[Charge, int]]:
    """The first charge that would take its limit over the maximum, with what was used so far."""
    for charge in charges:
        used = used_in(counters, charge.id, charge.window)
        if used + charge.add > charge.max:
            return charge, used
    return None


def add_charges(counters: Counters, charges: list[Charge], live_ids: set[str]) -> Counters:
    """The totals after the charges are added. Totals of limits the grant no longer has are dropped."""
    result: Counters = {identity: counter for identity, counter in counters.items() if identity in live_ids}
    for charge in charges:
        result[charge.id] = {
            "window": charge.window,
            "used": str(used_in(result, charge.id, charge.window) + charge.add),
        }
    return result


def subtract_charges(counters: Counters, charges: list[Charge]) -> Counters:
    """The totals after the charges are taken back. A total never goes below zero."""
    result: Counters = dict(counters)
    for charge in charges:
        counter = result.get(charge.id)
        if counter is None or counter["window"] != charge.window:
            continue
        used = int(counter["used"]) - charge.add
        result[charge.id] = {"window": charge.window, "used": str(max(used, 0))}
    return result


def limit_message(limit: dict[str, Any], charge: Charge, used: int) -> str:
    """The refusal in words when a limit is reached."""
    return "Limit %d of the grant is reached: %s. Used so far: %s. This call needs %s." % (
        charge.limit,
        describe_limit(limit),
        format_micros(used),
        format_micros(charge.add),
    )
