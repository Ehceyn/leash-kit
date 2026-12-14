"""The record: an append-only list of entries in which every entry carries the hash of the one before it.

Changing, removing or reordering an entry breaks every hash after it, so an
edit cannot go unnoticed by anyone who checks.

The exact format is in spec/record-format.md. Entries are plain dicts in that
format, the same in every language.
"""

from __future__ import annotations

import datetime
import random
import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional, Union

from .canonical import MAX_SAFE_INTEGER, canonicalize, hmac_sha256, js_text, sha256, to_json
from .errors import LeashError
from .store import Store
from .util import compact, iso_time, new_id, read_time

__all__ = ["GENESIS", "Checkpoint", "RecordLog", "Verifier", "VerifyProblem", "VerifyResult", "verify_entries"]

#: What the first entry of a record carries where later entries carry the hash of the entry before.
GENESIS = "0" * 64

_HASH = re.compile(r"[0-9a-f]{64}")
_MAX_PROBLEMS = 20
_PAGE = 500
_MISSING = object()


@dataclass(frozen=True)
class Checkpoint:
    """A position in the record and the hash found there.

    Keep one somewhere safe to prove later that nothing before it changed.
    """

    seq: int
    hash: str

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "hash": self.hash}


@dataclass(frozen=True)
class VerifyProblem:
    #: The position of the entry with the problem, or 0 when it concerns the record as a whole.
    seq: int
    problem: str

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "problem": self.problem}


@dataclass
class VerifyResult:
    ok: bool
    chain: str
    #: How many entries were checked.
    checked: int
    #: The position of the first entry checked. More than 1 means earlier entries were not part of the check.
    first_seq: int
    problems: list[VerifyProblem] = field(default_factory=list)
    #: The last entry checked.
    head: Optional[Checkpoint] = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ok": self.ok,
            "chain": self.chain,
            "checked": self.checked,
            "firstSeq": self.first_seq,
            "problems": [problem.to_dict() for problem in self.problems],
        }
        if self.head is not None:
            data["head"] = self.head.to_dict()
        return data


def read_key(key: Union[str, bytes, bytearray, None]) -> Optional[bytes]:
    """Turns the key someone configured into bytes. Text is read as UTF-8."""
    if key is None:
        return None
    if isinstance(key, str):
        data = key.encode("utf-8")
    elif isinstance(key, (bytes, bytearray)):
        data = bytes(key)
    else:
        data = b""
    if len(data) < 16:
        raise LeashError(
            "invalid_request", "the record key must be at least 16 bytes long. 32 random bytes is a good key"
        )
    return data


def hash_entry(entry: dict[str, Any], key: Optional[bytes] = None) -> str:
    """The hash of an entry: over everything in it except the ``hash`` field itself."""
    body = {name: value for name, value in entry.items() if name != "hash"}
    text = canonicalize(body)
    if entry.get("alg") == "hmac-sha256" and key is not None:
        return hmac_sha256(key, text)
    return sha256(text)


def _checkpoint(value: Any, what: str) -> Optional[Checkpoint]:
    """Reads a checkpoint that came from outside. One that cannot be a checkpoint is refused, not quietly never met."""
    if value is None:
        return None
    seq: Any = None
    digest: Any = None
    if isinstance(value, Checkpoint):
        seq, digest = value.seq, value.hash
    elif isinstance(value, Mapping):
        seq, digest = value.get("seq"), value.get("hash")
    position = _position(seq)
    if position is None or not isinstance(digest, str):
        raise LeashError("invalid_request", what + " must be a checkpoint: a position (seq) and a hash")
    return Checkpoint(position, digest)


def _position(value: Any) -> Optional[int]:
    """A valid position in a record, or ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and 1 <= value <= MAX_SAFE_INTEGER:
        return value
    return None


def _shown(value: Any) -> str:
    return "undefined" if value is _MISSING else js_text(value)


class Verifier:
    """Checks entries one at a time, so that a long record never has to be in memory at once.

    ``key``: the key the record was written with, if it was written with one.

    ``expect``: a checkpoint saved earlier. The check fails unless the record
    still holds exactly that hash at that position, which proves that nothing
    up to there was changed or removed since the checkpoint was taken.

    ``after``: when checking a slice that does not start at entry 1, the
    checkpoint of the entry just before the slice. Without it the slice's link
    to what came before is reported as unchecked.
    """

    def __init__(
        self,
        key: Union[str, bytes, None] = None,
        expect: Union[Checkpoint, dict[str, Any], None] = None,
        after: Union[Checkpoint, dict[str, Any], None] = None,
    ) -> None:
        self._key = read_key(key)
        self._expect = _checkpoint(expect, "expect")
        self._after = _checkpoint(after, "after")
        self._problems: list[VerifyProblem] = []
        self._problem_count = 0
        self._chain: Optional[str] = None
        # The "chain" of the first entry, to compare the others with: its text, or a marker when it had none.
        self._chain_seen: Any = _MISSING
        self._checked = 0
        self._first_seq = 0
        self._last: Optional[Checkpoint] = None
        self._expect_seen = False

    def _problem(self, seq: int, problem: str) -> None:
        self._problem_count += 1
        if len(self._problems) < _MAX_PROBLEMS:
            self._problems.append(VerifyProblem(seq, problem))

    def add(self, entry: Any) -> None:
        """Checks the next entry."""
        self._checked += 1
        if not isinstance(entry, dict):
            self._problem((self._last.seq if self._last is not None else 0) + 1, "the entry is not a JSON object")
            return
        seq = _position(entry.get("seq"))
        expected_seq = None if self._last is None else self._last.seq + 1
        if seq is None:
            self._problem(expected_seq or 0, 'the entry has no valid position ("seq")')
            return
        chain = entry.get("chain", _MISSING)
        entry_hash = entry.get("hash")
        prev = entry.get("prev")
        alg = entry.get("alg", _MISSING)
        version = entry.get("v", _MISSING)
        if isinstance(version, bool) or version != 1:
            self._problem(seq, "the entry has an unknown format version (%s)" % _shown(version))
        if not isinstance(chain, str):
            self._problem(seq, 'the entry does not say which record it belongs to ("chain")')
        if not isinstance(entry_hash, str) or _HASH.fullmatch(entry_hash) is None:
            self._problem(seq, "the entry has no valid hash")
        if not isinstance(prev, str) or _HASH.fullmatch(prev) is None:
            self._problem(seq, "the entry has no valid link to the entry before it")

        if self._last is None:
            self._first_seq = seq
            self._chain = chain if isinstance(chain, str) else None
            self._chain_seen = chain if isinstance(chain, str) else _MISSING
            if seq == 1:
                if prev != GENESIS:
                    self._problem(seq, "the first entry must not point at an earlier entry")
            elif self._after is None:
                self._problem(
                    seq,
                    "the entries start at position %d, so their link to the entries before them was not checked" % seq,
                )
            elif self._after.seq != seq - 1 or self._after.hash != prev:
                self._problem(seq, 'the entry does not follow the checkpoint given as "after"')
        else:
            if seq != expected_seq:
                self._problem(
                    seq, "position %d was expected here: an entry is missing, repeated or out of order" % expected_seq
                )
            if prev != self._last.hash:
                self._problem(
                    seq, "the entry does not point at the entry before it: something was changed, removed or inserted"
                )
            if type(chain) is not type(self._chain_seen) or chain != self._chain_seen:
                self._problem(seq, "the entry belongs to a different record")

        if self._key is not None and alg != "hmac-sha256":
            # Without this, someone without the key could rewrite the record using plain hashes.
            self._problem(seq, "the entry is not signed with the key, although a key was given")
        elif self._key is None and alg == "hmac-sha256":
            self._problem(seq, "the entry is signed with a key, and no key was given to check it with")
        elif alg != "sha256" and alg != "hmac-sha256":
            self._problem(seq, "the entry uses an unknown hash method (%s)" % _shown(alg))
        else:
            actual: Optional[str] = None
            try:
                actual = hash_entry(entry, self._key)
            except (TypeError, ValueError, RecursionError):
                self._problem(seq, "the entry cannot be hashed: it holds something that is not plain JSON")
            if actual is not None and actual != entry_hash:
                self._problem(seq, "the hash does not match the content: the entry was changed")

        if self._expect is not None and seq == self._expect.seq:
            self._expect_seen = True
            if entry_hash != self._expect.hash:
                self._problem(
                    seq, "the entry differs from the checkpoint: the record was rewritten after the checkpoint was taken"
                )
        self._last = Checkpoint(seq, entry_hash if isinstance(entry_hash, str) else "")

    def finish(self) -> VerifyResult:
        """The result, after the last entry was added."""
        if self._expect is not None and not self._expect_seen:
            last_seq = self._last.seq if self._last is not None else 0
            if last_seq < self._expect.seq:
                self._problem(
                    0,
                    "the record ends at position %d, before the checkpoint at %d: entries were removed from the end"
                    % (last_seq, self._expect.seq),
                )
            else:
                self._problem(0, "the entries do not include the checkpoint's position %d" % self._expect.seq)
        problems = list(self._problems)
        if self._problem_count > len(problems):
            problems.append(
                VerifyProblem(0, "%d further problems are not listed" % (self._problem_count - len(problems)))
            )
        return VerifyResult(
            ok=self._problem_count == 0,
            chain=self._chain or "",
            checked=self._checked,
            first_seq=self._first_seq,
            problems=problems,
            head=self._last,
        )


def verify_entries(
    entries: Iterable[Any],
    key: Union[str, bytes, None] = None,
    expect: Union[Checkpoint, dict[str, Any], None] = None,
    after: Union[Checkpoint, dict[str, Any], None] = None,
) -> VerifyResult:
    """Checks a list of entries, in order, as one chain.

    It recomputes every hash, checks that every entry points at the one before
    it, and that the positions run 1, 2, 3 with no gaps. It can be run by
    anyone who has the entries: an exported file is enough.

    What it cannot tell on its own is whether entries were cut off the end, or
    whether the whole record was rewritten by someone who had the key. A saved
    checkpoint (``expect``) settles both.
    """
    verifier = Verifier(key=key, expect=expect, after=after)
    for entry in entries:
        verifier.add(entry)
    return verifier.finish()


class RecordLog:
    """Read, export and check the record. Reached as ``leash.record``."""

    def __init__(
        self,
        store: Store,
        now: Callable[[], datetime.datetime],
        on_error: Callable[[BaseException, str], None],
        key: Optional[bytes] = None,
        make_id: Optional[Callable[[str], str]] = None,
        on_record: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self._store = store
        self._now = now
        self._on_error = on_error
        self._key = key
        self._new_id = make_id or new_id
        self._on_record = on_record

    def append(self, chain: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Adds an entry to the end of a chain. Used by the kit itself; a product has no reason to call it.

        A field whose value is ``None`` is left out, except ``input``, which
        may be the JSON value null.
        """
        alg = "sha256" if self._key is None else "hmac-sha256"
        entry_id = self._new_id("ev_")
        has_input = "input" in fields
        for attempt in range(100):
            head = self._store.head(chain)
            seq = 1
            prev = GENESIS
            if head is not None:
                if _position(head.get("seq")) is None or not isinstance(head.get("hash"), str):
                    raise LeashError("store", "the last entry of the record is not in the expected form")
                seq = int(head["seq"]) + 1
                prev = head["hash"]
            body = compact({"v": 1, "chain": chain, "seq": seq, "id": entry_id, "time": iso_time(self._now()), **fields})
            if has_input:
                body["input"] = fields["input"]
            body["prev"] = prev
            body["alg"] = alg
            body = to_json(body)
            entry = dict(body, hash=hash_entry(body, self._key))
            if self._store.append(chain, seq, entry):
                if self._on_record is not None:
                    try:
                        self._on_record(dict(entry))
                    except Exception as error:
                        self._on_error(error, "on_record")
                return entry
            # Another writer took this position. Look again, after a short pause that grows with each try.
            if attempt > 2:
                time.sleep(min(50, attempt) * random.random() / 1000)
        raise LeashError("conflict", "could not add to the record: too many writers at once. Nothing was recorded")

    def checkpoint(self, tenant_id: Optional[str] = None) -> Optional[Checkpoint]:
        """The last entry's position and hash.

        Save it somewhere the record's keeper cannot reach, and pass it to
        ``verify`` later.
        """
        head = self._store.head(tenant_id or "")
        if head is None:
            return None
        return Checkpoint(int(head["seq"]), head["hash"])

    def entries(
        self,
        tenant_id: Optional[str] = None,
        from_seq: Optional[int] = None,
        agent_id: Optional[str] = None,
        grant_id: Optional[str] = None,
        types: Optional[Iterable[str]] = None,
        since: Any = None,
        until: Any = None,
        limit: Optional[int] = None,
    ) -> Iterator[dict[str, Any]]:
        """Entries in order, one at a time, without loading the whole record.

        ``since`` is included and ``until`` is not. ``limit`` stops after that
        many entries.
        """
        if limit is not None and limit <= 0:
            return
        found = 0
        chain = tenant_id or ""
        wanted = None if types is None else set(types)
        start = None if since is None else read_time(since, "since")
        end = None if until is None else read_time(until, "until")
        seq = max(1, int(from_seq or 1))
        while True:
            page = self._store.read(chain, seq, _PAGE)
            for entry in page:
                if agent_id is not None and entry.get("agent") != agent_id:
                    continue
                if grant_id is not None and entry.get("grant") != grant_id:
                    continue
                if wanted is not None and entry.get("type") not in wanted:
                    continue
                moment = entry.get("time")
                if start is not None and not (isinstance(moment, str) and moment >= start):
                    continue
                if end is not None and not (isinstance(moment, str) and moment < end):
                    continue
                yield entry
                found += 1
                if limit is not None and found >= limit:
                    return
            if len(page) < _PAGE:
                return
            seq += len(page)

    def read(self, limit: Optional[int] = None, **query: Any) -> list[dict[str, Any]]:
        """Entries in order, oldest first. Takes what ``entries`` takes, and ``limit``."""
        return list(self.entries(limit=limit, **query))

    def verify(
        self, tenant_id: Optional[str] = None, expect: Union[Checkpoint, dict[str, Any], None] = None
    ) -> VerifyResult:
        """Checks the whole record of one tenant, as stored.

        See ``verify_entries`` for what is checked and what a checkpoint adds.
        """
        chain = tenant_id or ""
        verifier = Verifier(key=self._key, expect=expect)
        seq = 1
        while True:
            page = self._store.read(chain, seq, _PAGE)
            for entry in page:
                verifier.add(entry)
            if len(page) < _PAGE:
                break
            seq += len(page)
        result = verifier.finish()
        result.chain = chain
        return result

    def export(self, tenant_id: Optional[str] = None) -> Iterator[str]:
        """The record as text, one entry per line (JSON Lines), ready to hand to an auditor.

        The lines are in canonical form, so the file can be checked with
        ``leash-kit verify``, or with any implementation of the format. Write
        the file as UTF-8 with ``newline=""``.
        """
        chain = tenant_id or ""
        seq = 1
        while True:
            page = self._store.read(chain, seq, _PAGE)
            for entry in page:
                yield canonicalize(entry) + "\n"
            if len(page) < _PAGE:
                return
            seq += len(page)

    def tenants(self) -> list[str]:
        """The tenants that have a record. "" stands for the record of a product without tenants."""
        return self._store.chains()
