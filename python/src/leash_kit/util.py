"""Times, ids and the layout of the store. Internal."""

from __future__ import annotations

import datetime
import math
import re
import secrets
from typing import Any, Optional

from .canonical import has_half_pair, well_formed
from .errors import LeashError

# ------------------------------------------------------------------ time

_ISO_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
_TIME_INPUT = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,9}))?)?(Z|[+-][0-9]{2}:[0-9]{2})"
)

# 0001-01-01T00:00:00.000Z and 9999-12-31T23:59:59.999Z, the range both libraries can hold.
_MIN_TIME = -62135596800000
_MAX_TIME = 253402300799999

_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_MILLISECOND = datetime.timedelta(milliseconds=1)


def iso_from_ms(ms: Any) -> str:
    """A moment, given in milliseconds since 1970, as text: ``2026-12-11T10:05:00.000Z``."""
    if isinstance(ms, float):
        if not math.isfinite(ms):
            raise LeashError("invalid_request", "the time is not a valid date between the years 1 and 9999")
        ms = math.trunc(ms)
    if ms < _MIN_TIME or ms > _MAX_TIME:
        raise LeashError("invalid_request", "the time is not a valid date between the years 1 and 9999")
    moment = _EPOCH + datetime.timedelta(milliseconds=ms)
    return "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ" % (
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond // 1000,
    )


def ms_from_iso(time: str) -> int:
    """The reverse of ``iso_from_ms``, for text in exactly that form."""
    moment = datetime.datetime(
        int(time[0:4]),
        int(time[5:7]),
        int(time[8:10]),
        int(time[11:13]),
        int(time[14:16]),
        int(time[17:19]),
        int(time[20:23]) * 1000,
        tzinfo=datetime.timezone.utc,
    )
    return (moment - _EPOCH) // _MILLISECOND


def iso_time(moment: datetime.datetime) -> str:
    """A moment as text, always in this one form: ``2026-12-11T10:05:00.000Z``.

    Two such texts sort in the order of the moments they name, so they can be
    compared as plain strings. Anything finer than a millisecond is dropped.
    """
    if not isinstance(moment, datetime.datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise LeashError("invalid_request", "the time must be a datetime with a time zone")
    return iso_from_ms((moment - _EPOCH) // _MILLISECOND)


def read_time(value: Any, what: str) -> str:
    """Reads a time someone passed in.

    A ``datetime`` with a time zone, or text such as ``2027-01-31T00:00:00Z``
    or ``2027-01-31T09:30:00.5+01:00``. The text must name its time zone.
    Fractions of a second beyond milliseconds are dropped.
    """
    if isinstance(value, datetime.datetime) and value.tzinfo is not None and value.utcoffset() is not None:
        return iso_time(value)
    match = _TIME_INPUT.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise LeashError("invalid_request", what + " must be a time with a time zone, such as 2027-01-31T00:00:00Z")
    year, month, day, hour, minute = (int(match.group(i)) for i in range(1, 6))
    second = int(match.group(6) or "0")
    millisecond = int((match.group(7) or "").ljust(3, "0")[:3])
    zone = match.group(8)
    offset_minutes = 0
    if zone != "Z":
        offset_hours = int(zone[1:3])
        offset_rest = int(zone[4:6])
        if offset_hours > 23 or offset_rest > 59:
            raise LeashError("invalid_request", what + " is not a valid time: " + value)
        offset_minutes = (-1 if zone[0] == "-" else 1) * (offset_hours * 60 + offset_rest)
    try:
        local = datetime.datetime(
            year, month, day, hour, minute, second, millisecond * 1000, tzinfo=datetime.timezone.utc
        )
    except ValueError:
        raise LeashError("invalid_request", what + " is not a valid time: " + value) from None
    return iso_from_ms((local - _EPOCH) // _MILLISECOND - offset_minutes * 60000)


def is_iso_time(value: Any) -> bool:
    return isinstance(value, str) and _ISO_TIME.fullmatch(value) is not None


def window_key(per: str, time: str) -> str:
    """The name of the period a moment falls in, such as ``2026-12-11`` for a day. Periods follow the UTC clock."""
    if per == "minute":
        return time[:16]
    if per == "hour":
        return time[:13]
    if per == "day":
        return time[:10]
    if per == "month":
        return time[:7]
    return "all"


def add_seconds(time: str, seconds: Any) -> str:
    """Adds seconds to a time."""
    return iso_from_ms(ms_from_iso(time) + seconds * 1000)


# ------------------------------------------------------------------- ids


def new_id(prefix: str) -> str:
    """A new id: the prefix, then 32 random hex digits."""
    return prefix + secrets.token_hex(16)


_CONTROL = re.compile("[\x00-\x1f\x7f]")


def check_id(value: Any, what: str) -> str:
    """Checks an id that came from outside: text, 1 to 200 characters, no control characters."""
    if not isinstance(value, str) or value == "":
        raise LeashError("invalid_request", what + " must be a non-empty string")
    if has_half_pair(value) or _CONTROL.search(value) is not None or len(value) > 200:
        raise LeashError("invalid_request", what + " must be at most 200 characters, with no control characters")
    return value


def check_text(value: Any, what: str, maximum: int) -> Optional[str]:
    """Checks optional text that goes into stored data."""
    if value is None:
        return None
    if not isinstance(value, str) or has_half_pair(value) or len(value) > maximum:
        raise LeashError("invalid_request", "%s must be a string of at most %d characters" % (what, maximum))
    return value


# ---------------------------------------------------------- store keys


def _part(value: str) -> str:
    """Makes an id safe to use as one part of a key, where ``/`` separates the parts."""
    return value.replace("%", "%25").replace("/", "%2F")


class keys:  # noqa: N801 - a namespace, named as in the TypeScript library
    """Where things live in the store.

    The layout is part of the format: the TypeScript library uses the same
    keys, so both can work on one store.
    """

    all_grants = "grant/"
    all_approvals = "approval/"

    @staticmethod
    def grant(agent_id: str, user_id: str, tenant_id: Optional[str]) -> str:
        return "grant/%s/%s/%s" % (_part(tenant_id or ""), _part(agent_id), _part(user_id))

    @staticmethod
    def grants_of_tenant(tenant_id: str) -> str:
        return "grant/%s/" % _part(tenant_id)

    @staticmethod
    def grants_of_agent(tenant_id: str, agent_id: str) -> str:
        return "grant/%s/%s/" % (_part(tenant_id), _part(agent_id))

    @staticmethod
    def grant_id(grant_id: str) -> str:
        return "grant-id/" + _part(grant_id)

    @staticmethod
    def usage(grant_id: str) -> str:
        return "usage/" + _part(grant_id)

    @staticmethod
    def approval(tenant_id: Optional[str], grant_id: str, digest: str) -> str:
        return "approval/%s/%s/%s" % (_part(tenant_id or ""), _part(grant_id), digest)

    @staticmethod
    def approvals_of_grant(tenant_id: Optional[str], grant_id: str) -> str:
        return "approval/%s/%s/" % (_part(tenant_id or ""), _part(grant_id))

    @staticmethod
    def approvals_of_tenant(tenant_id: str) -> str:
        return "approval/%s/" % _part(tenant_id)

    @staticmethod
    def approval_id(approval_id: str) -> str:
        return "approval-id/" + _part(approval_id)


# ------------------------------------------------------------------ misc


def text_order(text: str) -> bytes:
    """A sort key that puts text in the order JavaScript compares strings in: by UTF-16 code units."""
    return text.encode("utf-16-be", "surrogatepass")


def compact(data: dict[str, Any]) -> dict[str, Any]:
    """A copy of a dict without the keys whose value is ``None``."""
    return {key: value for key, value in data.items() if value is not None}


def error_text(error: Any) -> str:
    """An error as one line of text, at most 500 characters, for the record."""
    if isinstance(error, BaseException):
        try:
            text = str(error) or type(error).__name__
        except Exception:
            text = type(error).__name__
    elif isinstance(error, str):
        text = error
    else:
        try:
            text = str(error)
        except Exception:
            text = "unknown error"
    text = well_formed(text)
    return text[:500] + "\u2026" if len(text) > 500 else text
