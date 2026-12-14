"""Plain JSON, its one canonical text, hashes, and exact decimals.

Everything here must give, for the same value, exactly what the TypeScript
library gives: the hashes in the record and the fingerprints of calls depend
on it. spec/vectors holds the cases both libraries are tested against.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import hashlib
import hmac
import math
import re
import uuid
from collections.abc import Mapping
from typing import Any, Optional

__all__ = [
    "MAX_SAFE_INTEGER",
    "NotJson",
    "NotJsonNumber",
    "call_digest",
    "canonicalize",
    "format_micros",
    "hmac_sha256",
    "is_object",
    "json_numbers",
    "sha256",
    "to_json",
    "to_micros",
]

#: The largest whole number a JSON number holds exactly: 2^53 - 1.
MAX_SAFE_INTEGER = 2**53 - 1

_MAX_DEPTH = 64
_PAIR = re.compile("([\ud800-\udbff])([\udc00-\udfff])")
_HALF = re.compile("[\ud800-\udfff]")


class NotJson(TypeError):
    """A value that cannot be read or written as JSON.

    The message is the kit's own and says nothing about the value, so it is
    safe to show to an agent.
    """


class NotJsonNumber(NotJson):
    """A number that a JSON number does not hold exactly."""

    def __init__(self) -> None:
        super().__init__("a number beyond what a JSON number holds exactly must be given as text")


def has_half_pair(text: str) -> bool:
    """True when the text holds half of a surrogate pair, which no JSON text may contain."""
    return _HALF.search(text) is not None


def well_formed(text: str) -> str:
    """Repairs text so that it is valid Unicode: half a surrogate pair becomes U+FFFD."""
    if _HALF.search(text) is None:
        return text
    # Two halves that belong together are one character written the long way.
    joined = _PAIR.sub(lambda m: chr(0x10000 + ((ord(m.group(1)) - 0xD800) << 10) + (ord(m.group(2)) - 0xDC00)), text)
    return _HALF.sub("\ufffd", joined)


def is_object(value: Any) -> bool:
    """True for a JSON object (a ``dict``)."""
    return isinstance(value, dict)


def is_number(value: Any) -> bool:
    """True for a finite JSON number. ``True`` and ``False`` are not numbers."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def to_json(value: Any) -> Any:
    """Turns a value into plain JSON, so that it can be stored, shown to a person and hashed.

    - A float that is not finite becomes ``None``.
    - A whole number beyond 2^53 - 1, and a ``Decimal``, become a number when
      the number JSON writes for them reads back as exactly that value: 2^53
      and ``Decimal("199.99")`` do, 2^53 + 1 does not. Any other is refused
      (``NotJsonNumber``): give it as text. Otherwise the kit would record,
      fingerprint and judge a number that is not the one the caller holds.
    - Dates and times become ISO 8601 text; a ``UUID`` becomes text; an ``Enum`` its value.
    - Tuples become lists. Dataclasses and pydantic models become objects.
    - Text is repaired so that it is valid Unicode.

    Raises ``NotJson`` (a ``TypeError``) for anything else (a ``set``,
    ``bytes``, an object of your own), for an object key that is not text, and
    for a value nested more than 64 levels deep, which includes any value that
    contains itself.
    """
    return _convert(value, 0)


def _convert(value: Any, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        raise NotJson("the value is nested too deeply, or contains itself")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, enum.Enum):
        return _convert(value.value, depth + 1)
    if isinstance(value, str):
        return well_formed(str.__str__(value))
    if isinstance(value, int):
        number = int(value)
        if -MAX_SAFE_INTEGER <= number <= MAX_SAFE_INTEGER:
            return number
        # Kept when the number that JSON writes for it reads back as exactly this whole number.
        # Any other would be recorded, fingerprinted and judged as a number it is not.
        try:
            nearest = float(number)
        except OverflowError:
            raise NotJsonNumber() from None
        if to_micros(abs(nearest)) == abs(number) * 10**_SCALE:
            return nearest
        raise NotJsonNumber()
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return None
        as_float = float(value)
        # The same test as for whole numbers: repr gives the digits that JSON writes.
        if math.isfinite(as_float) and decimal.Decimal(repr(as_float)) == value:
            return as_float
        raise NotJsonNumber()
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise NotJson("an object key must be text, not " + type(key).__name__)
            result[well_formed(str.__str__(key))] = _convert(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_convert(item, depth + 1) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _convert(getattr(value, field.name), depth + 1) for field in dataclasses.fields(value)
        }
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):  # a pydantic model
        return _convert(model_dump(mode="json"), depth + 1)
    raise NotJson("a value of type " + type(value).__name__ + " cannot be read as JSON")


def json_numbers(value: Any) -> Any:
    """A value read from JSON text, with its numbers as JSON holds them.

    Python reads a long run of digits as an exact whole number. Every other
    reader of the same text reads the nearest number JSON can hold, and the
    text may have been written from one. So that this library compares the
    same numbers as the others, a whole number beyond 2^53 - 1 is replaced by
    that nearest number.

    Returns the value itself when nothing in it changes. A whole number that
    no JSON number comes near is read as infinity, as those readers read it.
    """
    if value is None or isinstance(value, (bool, str, float)):
        return value
    if isinstance(value, int):
        if -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            return value
        try:
            return float(value)
        except OverflowError:
            return math.inf if value > 0 else -math.inf
    if isinstance(value, list):
        items: Optional[list[Any]] = None
        for index, item in enumerate(value):
            read = json_numbers(item)
            if read is not item:
                if items is None:
                    items = list(value)
                items[index] = read
        return value if items is None else items
    if isinstance(value, dict):
        members: Optional[dict[str, Any]] = None
        for key, item in value.items():
            read = json_numbers(item)
            if read is not item:
                if members is None:
                    members = dict(value)
                members[key] = read
        return value if members is None else members
    return value


def es_number(value: float) -> str:
    """Writes a float the way ECMAScript does, which is the way RFC 8785 requires."""
    if not math.isfinite(value):
        raise NotJson("a number that is not finite cannot be written as JSON")
    if value == 0:
        return "0"
    # repr gives the shortest digits that read back as this float: "0.001", "1e+21", "1.5e-07".
    text = repr(float(value))
    sign = ""
    if text[0] == "-":
        sign = "-"
        text = text[1:]
    mantissa, _, exponent_text = text.partition("e")
    whole, _, fraction = mantissa.partition(".")
    digits = whole + fraction
    # The decimal point sits after `point` digits. It may lie before or beyond them.
    point = len(whole) + (int(exponent_text) if exponent_text else 0)
    stripped = digits.lstrip("0")
    point -= len(digits) - len(stripped)
    digits = stripped.rstrip("0")
    count = len(digits)
    if count <= point <= 21:
        return sign + digits + "0" * (point - count)
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * (-point) + digits
    exponent = point - 1
    tail = ("+" if exponent >= 0 else "-") + str(abs(exponent))
    if count == 1:
        return sign + digits + "e" + tail
    return sign + digits[0] + "." + digits[1:] + "e" + tail


_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}
_NEEDS_ESCAPE = re.compile('["\\\\\x00-\x1f]')


def quote(text: str) -> str:
    """Text as a JSON string, escaped exactly as RFC 8785 requires."""
    return '"' + _NEEDS_ESCAPE.sub(lambda m: _ESCAPES.get(m.group(0)) or "\\u%04x" % ord(m.group(0)), text) + '"'


def write_number(value: Any) -> str:
    """A number as canonical text."""
    if isinstance(value, int):
        if -(2**53) <= value <= 2**53:
            return str(value)
        # A whole number that a JSON number cannot hold exactly is written as the nearest one it can.
        try:
            return es_number(float(value))
        except OverflowError:
            raise NotJson("a number that is not finite cannot be written as JSON") from None
    return es_number(value)


def canonicalize(value: Any) -> str:
    """Writes a JSON value in its one canonical form (RFC 8785).

    Keys sorted, no spaces, numbers and text written in a single fixed way. Two
    equal values always give the same text, in this library and in the
    TypeScript one, which is what makes the hashes comparable.

    Raises ``TypeError`` for a value that is not plain JSON. Pass values
    through ``to_json`` first.
    """
    return _write(value, 0)


def _utf16(key: str) -> bytes:
    return key.encode("utf-16-be")


def _write(value: Any, depth: int) -> str:
    if depth > _MAX_DEPTH:
        raise NotJson("the value is nested too deeply, or contains itself")
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return write_number(value)
    if isinstance(value, str):
        if has_half_pair(value):
            raise NotJson("text with half a surrogate pair cannot be written as JSON")
        return quote(value)
    if isinstance(value, list):
        return "[" + ",".join(_write(item, depth + 1) for item in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise NotJson("an object key must be text, not " + type(key).__name__)
            if has_half_pair(key):
                raise NotJson("a key with half a surrogate pair cannot be written as JSON")
        # RFC 8785 sorts keys by their UTF-16 code units.
        keys = sorted(value, key=_utf16)
        return "{" + ",".join(quote(key) + ":" + _write(value[key], depth + 1) for key in keys) + "}"
    raise NotJson("a " + type(value).__name__ + " cannot be written as JSON")


def js_text(value: Any) -> str:
    """A value as text for a message, the way the TypeScript library shows it.

    Text is quoted as JSON. Half a surrogate pair is written as an escape, so
    that the message itself is always valid text.
    """
    if isinstance(value, str):
        return _HALF.sub(lambda m: "\\u%04x" % ord(m.group(0)), quote(value))
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        try:
            return write_number(value)
        except TypeError:
            return "null"
    if isinstance(value, list):
        return "[" + ",".join(js_text(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(js_text(str(key)) + ":" + js_text(value[key]) for key in _js_order(value)) + "}"
    return repr(value)


def _js_order(value: dict[Any, Any]) -> list[Any]:
    """The keys of an object in the order JavaScript lists them: whole numbers first, in order, then the rest as written."""

    def is_index(key: Any) -> bool:
        return (
            isinstance(key, str)
            and key.isascii()
            and key.isdigit()
            and len(key) <= 10
            and (key == "0" or key[0] != "0")
            and int(key) < 2**32 - 1
        )

    return sorted((key for key in value if is_index(key)), key=int) + [key for key in value if not is_index(key)]


def sha256(text: str) -> str:
    """SHA-256 of a text, as 64 lowercase hex digits."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hmac_sha256(key: bytes, text: str) -> str:
    """HMAC-SHA-256 of a text, as 64 lowercase hex digits."""
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def call_digest(action: str, input: Any, args: dict[str, Any]) -> str:
    """The fingerprint of one call: the action, the input the agent sent and what the rules saw.

    An approval is tied to this fingerprint, so it cannot be spent on a call
    that differs in any way.
    """
    # Read as JSON first, so that a number JSON would not hold exactly is refused and never rounded into another call.
    return digest_of_json(action, to_json(input), to_json(args))


def digest_of_json(action: str, input: Any, args: dict[str, Any]) -> str:  # noqa: A002
    """``call_digest`` for an input and arguments that ``to_json`` has already read."""
    return sha256(canonicalize({"action": action, "args": args, "input": input}))


# ------------------------------------------------------- exact decimals

_SCALE = 6


def to_micros(value: Any) -> Optional[int]:
    """Converts a number to millionths, reading it the way it is written.

    199.99 is exactly 199990000. A number with more than six decimal places is
    rounded up. Returns ``None`` for anything that is not a number, and for a
    number that is negative or not finite.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value * 10**_SCALE if value >= 0 else None
    if not math.isfinite(value) or value < 0:
        return None
    if value == 0:
        return 0
    # The shortest text that reads back as this number: "199.99", "1e+21", "1.5e-7".
    mantissa, _, exponent_text = es_number(value).partition("e")
    whole, _, fraction = mantissa.partition(".")
    digits = whole + fraction
    point = len(whole) + (int(exponent_text) if exponent_text else 0)
    if point <= 0:
        integer_part = "0"
        fraction_part = "0" * (-point) + digits
    elif point >= len(digits):
        integer_part = digits + "0" * (point - len(digits))
        fraction_part = ""
    else:
        integer_part = digits[:point]
        fraction_part = digits[point:]
    kept = fraction_part[:_SCALE].ljust(_SCALE, "0")
    dropped = fraction_part[_SCALE:]
    micros = int(integer_part + kept)
    if dropped.strip("0") != "":
        micros += 1
    return micros


def format_micros(micros: int) -> str:
    """Writes millionths as an ordinary decimal: 199990000 gives "199.99"."""
    negative = micros < 0
    digits = str(-micros if negative else micros).rjust(_SCALE + 1, "0")
    whole = digits[:-_SCALE]
    fraction = digits[-_SCALE:].rstrip("0")
    return ("-" if negative else "") + whole + ("" if fraction == "" else "." + fraction)


def micros_to_number(micros: int) -> Any:
    """Millionths as a plain number, for display."""
    text = format_micros(micros)
    return float(text) if "." in text else int(text)
