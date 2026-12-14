"""leash-kit verify: checks an exported record file.

Anyone who has the file can run it; it needs no access to the product that
wrote the record.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Optional

from .canonical import MAX_SAFE_INTEGER, well_formed
from .record import Verifier, VerifyResult

__all__ = ["main", "run"]

USAGE = """Usage: leash-kit verify <file> [options]

Checks a record exported as JSON Lines (one entry per line): that no entry
was changed, removed, inserted or reordered.

Options:
  --expect <seq>:<hash>   A checkpoint saved earlier. The check fails unless the
                          record still holds exactly that hash at that position.
  --key-env <NAME>        The record was written with a key: read it, as text,
                          from this environment variable.
  --key-hex-env <NAME>    The same, for a key given as bytes: read it, as hex
                          digits, from this environment variable.
  --json                  Print the result as JSON.

Exit code: 0 the record is intact, 1 it is not, 2 the check could not be run.
"""

_EXPECT = re.compile(r"([0-9]+):([0-9a-f]{64})")
_HEX = re.compile(r"([0-9a-fA-F]{2})+")
_HALF = re.compile("[\ud800-\udfff]")


class _UsageError(Exception):
    pass


def _not_a_number(text: str) -> Any:
    raise ValueError("%s is not JSON" % text)


def _whole(text: str) -> Any:
    """A whole number in a line of the file.

    Python refuses to read a run of several thousand digits as a whole
    number. Such a line is still JSON, and the number is far beyond anything a
    JSON number holds, which is what it is read as here.
    """
    try:
        return int(text)
    except ValueError:
        return float(text)


def _lines_of(path: str) -> Iterator[str]:
    """The lines of a file.

    A line ends at a line feed and nowhere else: text inside an entry may
    hold characters that other tools take for line breaks (U+2028, U+2029,
    U+0085), and those must stay inside their line.
    """
    with open(path, encoding="utf-8", errors="replace", newline="\n") as file:
        for line in file:
            yield line[:-1] if line.endswith("\n") else line


def main(
    argv: list[str],
    out: Callable[[str], Any],
    err: Callable[[str], Any],
    env: Optional[Mapping[str, str]] = None,
) -> int:
    """Runs the command line and returns the exit code."""
    env = os.environ if env is None else env
    try:
        if len(argv) == 0 or "--help" in argv or "-h" in argv:
            out(USAGE)
            return 2 if len(argv) == 0 else 0
        command, rest = argv[0], argv[1:]
        if command != "verify":
            raise _UsageError('unknown command "%s"' % command)
        path: Optional[str] = None
        as_json = False
        key: Any = None
        expect: Optional[dict[str, Any]] = None
        index = 0
        while index < len(rest):
            arg = rest[index]

            def value() -> str:
                nonlocal index
                index += 1
                if index >= len(rest):
                    raise _UsageError("%s needs a value" % arg)
                return rest[index]

            if arg == "--json":
                as_json = True
            elif arg == "--expect":
                match = _EXPECT.fullmatch(value())
                digits = "" if match is None else match.group(1).lstrip("0")
                # A position is a whole number from 1 to 2^53 - 1. Anything else is a typing mistake, not a checkpoint.
                if match is None or not 1 <= len(digits) <= 16 or int(digits) > MAX_SAFE_INTEGER:
                    raise _UsageError("--expect must look like 152:<64 hex digits>")
                expect = {"seq": int(digits), "hash": match.group(2)}
            elif arg in ("--key-env", "--key-hex-env"):
                name = value()
                secret = env.get(name)
                if secret is None or secret == "":
                    raise _UsageError("the environment variable %s is not set" % name)
                if arg == "--key-env":
                    key = secret
                else:
                    if _HEX.fullmatch(secret) is None:
                        raise _UsageError("the environment variable %s does not hold hex digits" % name)
                    key = bytes.fromhex(secret)
            elif arg.startswith("--"):
                raise _UsageError("unknown option %s" % arg)
            elif path is None:
                path = arg
            else:
                raise _UsageError("give one file")
            index += 1
        if path is None:
            raise _UsageError("give the file to check")

        verifier = Verifier(key=key, expect=expect)
        line_number = 0
        unreadable = 0
        for raw in _lines_of(path):
            line_number += 1
            # Some editors and shells put a byte order mark at the start of a file.
            line = raw[1:] if line_number == 1 and raw.startswith("\ufeff") else raw
            # Empty lines, and the carriage return of a file with Windows line ends, are not entries.
            if line.strip(" \t\r\n") == "":
                continue
            entry: Any
            try:
                entry = json.loads(line, parse_constant=_not_a_number, parse_int=_whole)
            except (ValueError, RecursionError):
                unreadable += 1
                entry = "line %d is not JSON" % line_number
            verifier.add(entry)
        result = verifier.finish()
        if as_json:
            text = json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n"
            # Half a surrogate pair cannot be written as text. JSON has an escape for it.
            out(_HALF.sub(lambda half: "\\u%04x" % ord(half.group(0)), text))
        else:
            out(well_formed(_report(path, result, unreadable)))
        return 0 if result.ok else 1
    except _UsageError as error:
        err("leash-kit: %s\n\n%s" % (error, USAGE))
        return 2
    except Exception as error:  # noqa: BLE001 - whatever went wrong, the check could not be run
        err("leash-kit: %s\n" % (error,))
        return 2


def _report(path: str, result: VerifyResult, unreadable: int) -> str:
    lines: list[str] = []
    name = "no tenant" if result.chain == "" else 'tenant "%s"' % result.chain
    if result.checked == 0:
        lines.append("%s: no entries." % path)
    else:
        lines.append(
            "%s: %d %s (%s), positions %d to %s."
            % (
                path,
                result.checked,
                "entry" if result.checked == 1 else "entries",
                name,
                result.first_seq,
                "?" if result.head is None else result.head.seq,
            )
        )
    if result.ok:
        lines.append("INTACT. Every entry matches its hash and follows the entry before it.")
        if result.head is not None:
            lines.append("Checkpoint: %d:%s" % (result.head.seq, result.head.hash))
            lines.append("Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to")
            lines.append("--expect later proves that nothing up to this point was changed or removed.")
    else:
        lines.append("NOT INTACT.")
        for problem in result.problems:
            if problem.seq == 0:
                lines.append("  %s" % problem.problem)
            else:
                lines.append("  entry %d: %s" % (problem.seq, problem.problem))
        if unreadable > 0:
            lines.append("  %d %s not JSON." % (unreadable, "line is" if unreadable == 1 else "lines are"))
    return "\n".join(lines) + "\n"


def run() -> None:
    """The ``leash-kit`` command."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            # The same bytes on every system: UTF-8, as the TypeScript command writes.
            reconfigure(encoding="utf-8", errors="replace", newline="\n")
    sys.exit(main(sys.argv[1:], sys.stdout.write, sys.stderr.write, os.environ))
