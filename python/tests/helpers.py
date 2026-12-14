"""Shared by the tests: a kit with a clock the test controls, and a store that can be told to fail."""

from __future__ import annotations

import contextlib
import datetime
import math
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any, Optional

import pytest

import leash_kit
from leash_kit import Allowed, Denied, Leash, LeashError, MemoryStore, Pending, Principal
from leash_kit.util import ms_from_iso, read_time

AGENT = "agent-books"
USER = "user-ada"
WHO = Principal(AGENT, USER)

_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


class Clock:
    """A clock that only moves when the test moves it."""

    def __init__(self, start: str = "2026-12-11T09:00:00.000Z") -> None:
        self._ms: float = ms_from_iso(read_time(start, "start"))

    def now(self) -> datetime.datetime:
        return _EPOCH + datetime.timedelta(milliseconds=math.trunc(self._ms))

    def set(self, time: str) -> None:
        self._ms = ms_from_iso(read_time(time, "time"))

    def forward(self, seconds: float) -> None:
        self._ms += seconds * 1000


class Kit:
    def __init__(self, store: Any = None, **options: Any) -> None:
        self.store = MemoryStore() if store is None else store
        self.clock = Clock()
        self.errors: list[tuple[BaseException, str]] = []
        self._id = 0
        self._lock = threading.Lock()
        settings: dict[str, Any] = {
            "now": self.clock.now,
            "ids": self._ids,
            "on_error": lambda error, context: self.errors.append((error, context)),
            "approval_poll_ms": 10,
        }
        settings.update(options)
        self.leash = Leash(self.store, **settings)

    def _ids(self, prefix: str) -> str:
        with self._lock:
            self._id += 1
            return "%s%04d" % (prefix, self._id)

    def entries(self, tenant_id: Optional[str] = None) -> list[dict[str, Any]]:
        """All entries of the record, for the tenant given or for none."""
        return self.leash.record.read(tenant_id=tenant_id)

    def types(self, tenant_id: Optional[str] = None) -> list[str]:
        """The types of all entries, in order."""
        return [entry["type"] for entry in self.entries(tenant_id)]

    def contexts(self) -> list[str]:
        return [context for _, context in self.errors]


def setup(store: Any = None, **options: Any) -> Kit:
    """A kit on a fresh store, with a clock the test controls and ids that count up."""
    return Kit(store, **options)


def bookkeeper(**extra: Any) -> dict[str, Any]:
    """A bookkeeping grant: read freely, pay up to 500 alone, ask above that, never above 10,000, never touch payroll."""
    grant: dict[str, Any] = {
        "agent_id": AGENT,
        "user_id": USER,
        "label": "Bookkeeping assistant",
        "rules": [
            {"action": ["invoices.read", "transactions.categorise"], "effect": "allow"},
            {"action": "payments.create", "effect": "allow"},
            {
                "action": "payments.create",
                "effect": "approve",
                "when": [{"arg": "amount", "op": "gt", "value": 500}],
                "note": "Payments above 500 need a person.",
            },
            {"action": "payments.create", "effect": "deny", "when": [{"arg": "amount", "op": "gt", "value": 10000}]},
            {"action": "payroll.*", "effect": "deny", "note": "Payroll is off limits."},
        ],
    }
    grant.update(extra)
    return grant


@contextlib.contextmanager
def fails(code: str, message: Optional[str] = None):
    """Asserts that the work fails with a ``LeashError`` of the given code."""
    with pytest.raises(LeashError) as raised:
        yield raised
    assert raised.value.code == code, raised.value.message
    if message is not None:
        assert re.search(message, raised.value.message), raised.value.message


def allowed(decision: Any) -> Allowed:
    assert isinstance(decision, Allowed), getattr(decision, "message", decision)
    assert decision.status == "allowed"
    return decision


def denied(decision: Any) -> Denied:
    assert isinstance(decision, Denied), decision
    assert decision.status == "denied"
    return decision


def pending(decision: Any) -> Pending:
    assert isinstance(decision, Pending), getattr(decision, "message", decision)
    assert decision.status == "pending"
    return decision


class FlakyStore(MemoryStore):
    """A store that can be told to fail, to test what happens when the database is down."""

    def __init__(self) -> None:
        super().__init__()
        #: Called before every operation; raise from it to make that operation fail.
        self.before: Callable[[str, str], None] = lambda operation, target: None

    def down(self, when: Callable[[str, str], bool]) -> None:
        def check(operation: str, target: str) -> None:
            if when(operation, target):
                raise OSError("the database is down")

        self.before = check

    def up(self) -> None:
        self.before = lambda operation, target: None

    def get(self, key):
        self.before("get", key)
        return super().get(key)

    def put(self, key, value, expected_version):
        self.before("put", key)
        return super().put(key, value, expected_version)

    def delete(self, key, expected_version):
        self.before("delete", key)
        return super().delete(key, expected_version)

    def list(self, prefix):
        self.before("list", prefix)
        return super().list(prefix)

    def append(self, chain, seq, entry):
        self.before("append", str(entry.get("type")))
        return super().append(chain, seq, entry)


def together(count: int, work: Callable[[int], Any]) -> list[Any]:
    """Runs the work from many threads at the same moment, and returns what each answered."""
    results: list[Any] = [None] * count
    start = threading.Barrier(count)

    def one(index: int) -> None:
        try:
            start.wait(timeout=30)
            results[index] = work(index)
        except BaseException as error:  # noqa: BLE001 - handed to the test
            results[index] = error

    threads = [threading.Thread(target=one, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return results


def python_env(extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    """The environment for a fresh Python process that can import the library under test."""
    settings = dict(os.environ)
    source = os.path.dirname(os.path.dirname(os.path.abspath(leash_kit.__file__)))
    settings["PYTHONPATH"] = source + (os.pathsep + settings["PYTHONPATH"] if settings.get("PYTHONPATH") else "")
    settings.update(extra or {})
    return settings


def python(*arguments: str, env: Optional[dict[str, str]] = None) -> "subprocess.CompletedProcess[bytes]":
    """Runs Python in a fresh process. What it printed comes back as bytes, exactly as written."""
    return subprocess.run([sys.executable, *arguments], capture_output=True, timeout=120, env=python_env(env))
