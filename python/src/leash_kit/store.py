"""Where the kit keeps its state, and a store that lives in memory."""

from __future__ import annotations

import json
import threading
from typing import Any, NamedTuple, Optional, Protocol, runtime_checkable

from .canonical import canonicalize

__all__ = ["MemoryStore", "Store", "StoredItem"]


class StoredItem(NamedTuple):
    """One thing in the store: its key, its value, and a version that changes on every write."""

    key: str
    value: dict[str, Any]
    version: int


@runtime_checkable
class Store(Protocol):
    """Where the kit keeps its state.

    Eight small operations, so that it can sit on whatever database the
    product already uses.

    The store holds two things:

    1. **Items**: values under keys, each with a version. A write names the
       version it expects and fails if the item has changed since. The kit
       builds everything that must not go wrong under load (limits, approvals
       used once, the off switch) on that one guarantee.
    2. **The record**: for each chain, entries numbered 1, 2, 3 and so on. An
       entry can only be added at the next free number, and is never changed.

    Rules an implementation must keep. ``leash_kit.testing.check_store``
    checks them:

    - A version is a whole number above 0. A key never gets the same version
      twice, also not after it was deleted and written again.
    - ``put``, ``delete`` and ``append`` take effect completely or not at all,
      also when several threads or processes call them at the same moment.
    - Values come back equal to what was written. The store must not share
      objects with its caller: return copies.
    - Every method may be called from any thread.
    """

    def get(self, key: str) -> Optional[StoredItem]:
        """The item under a key, or ``None``."""
        ...

    def put(self, key: str, value: dict[str, Any], expected_version: int) -> bool:
        """Writes a value if the item's version is still ``expected_version``.

        Pass 0 to say "the key must not exist yet". Answers ``False``, and
        changes nothing, when the version is different.
        """
        ...

    def delete(self, key: str, expected_version: int) -> bool:
        """Removes an item if its version is still ``expected_version``.

        Answers ``False`` when it is not, or the key is gone.
        """
        ...

    def list(self, prefix: str) -> list[StoredItem]:
        """Every item whose key starts with the prefix, in any order."""
        ...

    def append(self, chain: str, seq: int, entry: dict[str, Any]) -> bool:
        """Adds an entry to a chain at position ``seq``.

        Answers ``False``, and changes nothing, unless ``seq`` is exactly one
        more than the chain's last position (1 for a chain with no entries).
        """
        ...

    def head(self, chain: str) -> Optional[dict[str, Any]]:
        """The last entry of a chain, or ``None`` for a chain with no entries."""
        ...

    def read(self, chain: str, from_seq: int, limit: int) -> list[dict[str, Any]]:
        """Up to ``limit`` entries of a chain in order, starting at position ``from_seq``."""
        ...

    def chains(self) -> list[str]:
        """The names of all chains that have entries."""
        ...


class MemoryStore:
    """A store that lives in memory and is gone when the process ends.

    For tests, demos and trying the kit out. Use ``SqliteStore``, or a store
    on your own database, for anything that must last.
    """

    def __init__(self) -> None:
        # Values are kept as text, so that nothing the caller holds can change what is stored.
        self._items: dict[str, tuple[str, int]] = {}
        self._chains: dict[str, list[str]] = {}
        self._version = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[StoredItem]:
        with self._lock:
            item = self._items.get(key)
        return None if item is None else StoredItem(key, json.loads(item[0]), item[1])

    def put(self, key: str, value: dict[str, Any], expected_version: int) -> bool:
        text = canonicalize(value)
        with self._lock:
            current = self._items.get(key)
            if (0 if current is None else current[1]) != expected_version:
                return False
            self._version += 1
            self._items[key] = (text, self._version)
            return True

    def delete(self, key: str, expected_version: int) -> bool:
        with self._lock:
            current = self._items.get(key)
            if current is None or current[1] != expected_version:
                return False
            del self._items[key]
            return True

    def list(self, prefix: str) -> list[StoredItem]:
        with self._lock:
            found = [(key, item) for key, item in self._items.items() if key.startswith(prefix)]
        return [StoredItem(key, json.loads(text), version) for key, (text, version) in found]

    def append(self, chain: str, seq: int, entry: dict[str, Any]) -> bool:
        text = canonicalize(entry)
        with self._lock:
            entries = self._chains.get(chain)
            if seq != (0 if entries is None else len(entries)) + 1:
                return False
            if entries is None:
                entries = self._chains[chain] = []
            entries.append(text)
            return True

    def head(self, chain: str) -> Optional[dict[str, Any]]:
        with self._lock:
            entries = self._chains.get(chain)
            text = entries[-1] if entries else None
        return None if text is None else json.loads(text)

    def read(self, chain: str, from_seq: int, limit: int) -> list[dict[str, Any]]:
        start = max(1, int(from_seq)) - 1
        with self._lock:
            texts = list(self._chains.get(chain, [])[start : start + max(0, int(limit))])
        return [json.loads(text) for text in texts]

    def chains(self) -> list[str]:
        with self._lock:
            names = list(self._chains)
        # In the order the TypeScript library's memory store gives them: by UTF-16 code unit.
        return sorted(names, key=lambda name: name.encode("utf-16-be", "surrogatepass"))
