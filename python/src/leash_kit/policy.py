"""The rules of a grant: checking that they are well formed, and deciding what they say about one call.

Nothing in this file reads a clock, a store or the network. Given the same
rules and the same call it always gives the same answer, and the TypeScript
library gives that answer too (spec/vectors/policy.json holds the cases both
are tested against).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, NoReturn, Optional

from .canonical import MAX_SAFE_INTEGER, NotJsonNumber, is_number, js_text, json_numbers, to_json, write_number
from .errors import LeashError

__all__ = ["Verdict", "check_action_name", "check_limits", "check_rules", "evaluate_rules", "pattern_matches"]

_ACTION_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,127}")

# The parts of a path, separated by dots. A part holds no dot, no space of any kind and no control character.
# The class is spelled out, and not written as \s, so that every implementation reads it the same way.
_NOT_IN_A_PART = (
    (0x0000, 0x0020),
    (0x002E, 0x002E),
    (0x007F, 0x00A0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x2028, 0x2029),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x3000, 0x3000),
    (0xFEFF, 0xFEFF),
)
_PART = "[^" + "".join("%s-%s" % (re.escape(chr(first)), re.escape(chr(last))) for first, last in _NOT_IN_A_PART) + "]+"
_ARG_PATH = re.compile(_PART + "(?:[.]" + _PART + ")*")

_EFFECTS = ("allow", "approve", "deny")
_OPERATORS = ("eq", "ne", "in", "nin", "lt", "lte", "gt", "gte", "exists")
_PERIODS = ("minute", "hour", "day", "month", "grant")

_MAX_RULES = 200
_MAX_LIMITS = 50
_MAX_CONDITIONS = 20
_MAX_PATTERNS = 100
_MAX_LIST = 1000
_MAX_NOTE = 500


def _invalid(where: str, problem: str) -> NoReturn:
    raise LeashError("invalid_grant", "%s: %s" % (where, problem))


def check_action_name(value: Any) -> str:
    """Checks the name of an action: letters, digits and ``_ . : / -``, at most 128 characters."""
    if not isinstance(value, str) or _ACTION_NAME.fullmatch(value) is None:
        raise LeashError(
            "invalid_request",
            "an action name must be 1 to 128 letters, digits or _ . : / - and start with a letter, digit or _ "
            "(got %s)" % js_text(value),
        )
    return value


def pattern_matches(pattern: str, action: str) -> bool:
    """True when the pattern covers the action.

    ``*`` covers everything; ``pay.*`` covers every name that starts with ``pay.``.
    """
    if pattern.endswith("*"):
        return action.startswith(pattern[:-1])
    return pattern == action


def _check_pattern(value: Any, where: str) -> str:
    if not isinstance(value, str):
        _invalid(where, "must be a string")
    stem = value[:-1] if value.endswith("*") else value
    if "*" in stem:
        _invalid(where, "may contain * only as its last character")
    if (value != "*") if stem == "" else (_ACTION_NAME.fullmatch(stem) is None):
        _invalid(where, 'is not an action name or a pattern such as "payments.*" (got %s)' % js_text(value))
    return value


def _check_patterns(value: Any, where: str, known: Optional[Iterable[str]]) -> list[str]:
    is_list = isinstance(value, list)
    items = value if is_list else [value]
    if len(items) == 0:
        _invalid(where, "must name at least one action")
    if len(items) > _MAX_PATTERNS:
        _invalid(where, "must name at most %d actions" % _MAX_PATTERNS)
    patterns = [_check_pattern(item, "%s[%d]" % (where, index) if is_list else where) for index, item in enumerate(items)]
    if known is not None:
        actions = list(known)
        for pattern in patterns:
            if not any(pattern_matches(pattern, action) for action in actions):
                _invalid(
                    where,
                    '"%s" matches none of the actions this product defines. '
                    "Check the spelling, or allow unknown actions for this grant" % pattern,
                )
    return patterns


def _check_note(value: Any, where: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        _invalid(where, "must be a string")
    if len(value) > _MAX_NOTE:
        _invalid(where, "must be at most %d characters" % _MAX_NOTE)
    return value


def _check_path(value: Any, where: str) -> str:
    if not isinstance(value, str) or len(value) > 200 or _ARG_PATH.fullmatch(value) is None:
        _invalid(where, 'must name an argument, such as "amount" or "supplier.country"')
    return value


def _only_keys(value: Any, allowed: tuple[str, ...], where: str) -> None:
    if not isinstance(value, dict):
        _invalid(where, "must be an object")
    # Sorted, so that the field named in the message does not depend on the order the fields were written in.
    for key in sorted(value, key=lambda name: name.encode("utf-16-be")):
        if key not in allowed:
            _invalid(where, 'has an unknown field "%s" (known fields: %s)' % (key, ", ".join(allowed)))


def _plain(value: Any, where: str) -> Any:
    """The value as plain JSON, so that what is checked is what will be stored."""
    try:
        return to_json(value)
    except NotJsonNumber:
        _invalid(where, "must not hold a number beyond what a JSON number holds exactly. Give it as text")
    except TypeError:
        _invalid(where, "must be plain data, nested at most 64 levels deep")


def _one_of(value: Any, choices: tuple[str, ...]) -> bool:
    return isinstance(value, str) and value in choices


def _check_condition(value: Any, where: str) -> dict[str, Any]:
    _only_keys(value, ("arg", "op", "value"), where)
    arg = _check_path(value.get("arg"), where + ".arg")
    op = value.get("op")
    if not _one_of(op, _OPERATORS):
        _invalid(where + ".op", "must be one of " + ", ".join(_OPERATORS))
    operand = value.get("value")
    if op in ("eq", "ne"):
        if not (isinstance(operand, (str, bool)) or is_number(operand)):
            _invalid(where + ".value", 'must be a string, a number or true/false for "%s"' % op)
    elif op in ("in", "nin"):
        if not isinstance(operand, list) or len(operand) == 0 or len(operand) > _MAX_LIST:
            _invalid(where + ".value", 'must be a list of 1 to %d values for "%s"' % (_MAX_LIST, op))
        all_strings = all(isinstance(item, str) for item in operand)
        all_numbers = all(is_number(item) for item in operand)
        if not all_strings and not all_numbers:
            _invalid(where + ".value", 'must be a list of strings or a list of numbers for "%s"' % op)
    elif op == "exists":
        if not isinstance(operand, bool):
            _invalid(where + ".value", 'must be true or false for "exists"')
    else:
        if not is_number(operand):
            _invalid(where + ".value", 'must be a number for "%s"' % op)
    return {"arg": arg, "op": op, "value": operand}


def check_rules(rules: Any, known_actions: Optional[Iterable[str]] = None) -> list[dict[str, Any]]:
    """Checks rules as someone wrote them and returns them in stored form.

    ``known_actions``: the actions the product has defined. A rule that can
    match none of them is refused as a likely typing mistake.

    Raises ``LeashError`` (``invalid_grant``) naming the faulty field.
    """
    value = _plain(rules, "rules")
    if not isinstance(value, list):
        _invalid("rules", "must be a list")
    if len(value) > _MAX_RULES:
        _invalid("rules", "must hold at most %d rules" % _MAX_RULES)
    known = None if known_actions is None else list(known_actions)
    result = []
    for index, item in enumerate(value):
        where = "rules[%d]" % index
        _only_keys(item, ("action", "effect", "when", "note"), where)
        if "action" not in item:
            _invalid(where + ".action", "is required")
        action = _check_patterns(item["action"], where + ".action", known)
        effect = item.get("effect")
        if not _one_of(effect, _EFFECTS):
            _invalid(where + ".effect", "must be one of " + ", ".join(_EFFECTS))
        rule: dict[str, Any] = {"action": action, "effect": effect}
        when = item.get("when")
        if when is not None:
            if not isinstance(when, list):
                _invalid(where + ".when", "must be a list of conditions")
            if len(when) > _MAX_CONDITIONS:
                _invalid(where + ".when", "must hold at most %d conditions" % _MAX_CONDITIONS)
            if len(when) > 0:
                rule["when"] = [
                    _check_condition(condition, "%s.when[%d]" % (where, i)) for i, condition in enumerate(when)
                ]
        note = _check_note(item.get("note"), where + ".note")
        if note is not None:
            rule["note"] = note
        result.append(rule)
    return result


def _decimal_places(value: Any) -> int:
    """How many decimal places a number is written with: 2 for 199.99, 0 for 100."""
    mantissa, _, exponent_text = write_number(value).partition("e")
    fraction = mantissa.partition(".")[2]
    return max(0, len(fraction) - (int(exponent_text) if exponent_text else 0))


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) or float(value).is_integer()


def check_limits(limits: Any, known_actions: Optional[Iterable[str]] = None) -> list[dict[str, Any]]:
    """Checks limits as someone wrote them and returns them in stored form."""
    if limits is None:
        return []
    value = _plain(limits, "limits")
    if not isinstance(value, list):
        _invalid("limits", "must be a list")
    if len(value) > _MAX_LIMITS:
        _invalid("limits", "must hold at most %d limits" % _MAX_LIMITS)
    known = None if known_actions is None else list(known_actions)
    result = []
    for index, item in enumerate(value):
        where = "limits[%d]" % index
        _only_keys(item, ("action", "max", "per", "sum", "note"), where)
        action = ["*"] if item.get("action") is None else _check_patterns(item["action"], where + ".action", known)
        per = item.get("per")
        if not _one_of(per, _PERIODS):
            _invalid(where + ".per", "must be one of " + ", ".join(_PERIODS))
        maximum = item.get("max")
        if not is_number(maximum) or maximum < 0 or maximum > MAX_SAFE_INTEGER:
            _invalid(where + ".max", "must be a number that is zero or more")
        limit: dict[str, Any] = {"action": action, "max": 0 if maximum == 0 else maximum, "per": per}
        if item.get("sum") is not None:
            limit["sum"] = _check_path(item["sum"], where + ".sum")
            if _decimal_places(maximum) > 6:
                _invalid(where + ".max", "may have at most 6 decimal places")
        elif not _is_whole(maximum):
            _invalid(
                where + ".max", 'must be a whole number, because this limit counts calls. Add "sum" to cap a total instead'
            )
        note = _check_note(item.get("note"), where + ".note")
        if note is not None:
            limit["note"] = note
        result.append(limit)
    return result


# ------------------------------------------------------------ deciding


def lookup(args: Any, path: str) -> tuple[bool, Any]:
    """Follows a path such as ``supplier.country`` into the arguments."""
    current = args
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _kind_of(value: Any) -> Optional[str]:
    """The kind of a value, for comparing like with like. ``True`` is not a number."""
    if isinstance(value, str):
        return "string"
    if isinstance(value, bool):
        return "boolean"
    if is_number(value):
        return "number"
    return None


def _test(condition: dict[str, Any], args: dict[str, Any]) -> str:
    """The value of one condition: "yes", "no", or "unknown" when it cannot be told."""
    found, value = lookup(args, condition["arg"])
    op = condition["op"]
    operand = condition["value"]
    if op == "exists":
        return "yes" if found == operand else "no"
    # An argument that is missing, or of another kind than the rule compares with,
    # cannot be judged. The rule decides below what that means; it never counts as "fine".
    if not found:
        return "unknown"
    kind = _kind_of(value)
    if kind is None:
        return "unknown"
    if op in ("eq", "ne"):
        if kind != _kind_of(operand):
            return "unknown"
        return "yes" if (value == operand) == (op == "eq") else "no"
    if op in ("in", "nin"):
        if kind != _kind_of(operand[0]):
            return "unknown"
        return "yes" if any(value == item for item in operand) == (op == "in") else "no"
    if kind != "number":
        return "unknown"
    if op == "lt":
        answer = value < operand
    elif op == "lte":
        answer = value <= operand
    elif op == "gt":
        answer = value > operand
    else:
        answer = value >= operand
    return "yes" if answer else "no"


def _test_all(conditions: Optional[list[dict[str, Any]]], args: dict[str, Any]) -> tuple[str, Optional[str]]:
    """All conditions together: one "no" settles it, otherwise one "unknown" leaves it open."""
    unclear: Optional[str] = None
    for condition in conditions or []:
        truth = _test(condition, args)
        if truth == "no":
            return "no", None
        if truth == "unknown" and unclear is None:
            unclear = condition["arg"]
    return ("yes", None) if unclear is None else ("unknown", unclear)


@dataclass(frozen=True)
class Verdict:
    """What the rules say about one call."""

    #: "allow", "approve" or "deny".
    effect: str
    #: The decision in words.
    message: str
    #: The position, counting from 1, of the rule that decided. ``None`` when no rule applied, which means "deny".
    rule: Optional[int] = None
    #: An argument that a rule needed and could not read (missing, or of the wrong kind).
    unclear: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"effect": self.effect, "message": self.message}
        if self.rule is not None:
            data["rule"] = self.rule
        if self.unclear is not None:
            data["unclear"] = self.unclear
        return data


def _unclear_text(arg: str) -> str:
    return ' The rule could not be checked because "%s" is missing or of the wrong kind, so it was applied.' % arg


def evaluate_rules(rules: list[dict[str, Any]], action: str, args: dict[str, Any]) -> Verdict:
    """Decides what a grant's rules say about one call.

    Every rule whose action matches is considered. A rule that refuses wins
    over one that asks for approval, which wins over one that allows. If no
    rule allows the call, it is refused.

    A condition on an argument that is missing or of the wrong kind cannot be
    checked. Such a rule is applied if it refuses or asks for approval, and
    skipped if it allows. Leaving an argument out can therefore never make a
    call more permitted.

    Numbers are compared as JSON holds them. A whole number beyond 2^53 - 1
    is taken as the nearest JSON number, which is what every other reader of
    the same JSON text takes it as.
    """
    rules = json_numbers(rules)
    args = json_numbers(args)
    first: dict[str, tuple[int, Optional[str]]] = {}
    skipped_allow: Optional[str] = None
    for index, rule in enumerate(rules):
        if not any(pattern_matches(pattern, action) for pattern in rule["action"]):
            continue
        truth, unclear = _test_all(rule.get("when"), args)
        if truth == "no":
            continue
        if truth == "unknown" and rule["effect"] == "allow":
            if skipped_allow is None:
                skipped_allow = unclear
            continue
        if rule["effect"] not in first:
            first[rule["effect"]] = (index + 1, unclear)

    def note(position: int) -> str:
        text = rules[position - 1].get("note")
        return "" if text is None else " Note on the rule: %s" % text

    if "deny" in first:
        position, unclear = first["deny"]
        message = (
            'Rule %d of the grant refuses "%s".' % (position, action)
            + ("" if unclear is None else _unclear_text(unclear))
            + note(position)
        )
        return Verdict("deny", message, position, unclear)
    if "approve" in first:
        position, unclear = first["approve"]
        message = (
            'Rule %d of the grant asks for a person\'s approval of "%s".' % (position, action)
            + ("" if unclear is None else _unclear_text(unclear))
            + note(position)
        )
        return Verdict("approve", message, position, unclear)
    if "allow" in first:
        position, _ = first["allow"]
        return Verdict("allow", 'Rule %d of the grant allows "%s".' % (position, action), position)
    message = 'No rule of the grant allows "%s".' % action
    if skipped_allow is not None:
        message += ' A rule that could allow it was not applied because "%s" is missing or of the wrong kind.' % skipped_allow
    return Verdict("deny", message, None, skipped_allow)
