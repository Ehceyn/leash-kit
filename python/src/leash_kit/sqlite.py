"""A store in one SQLite file, using the ``sqlite3`` module that ships with Python."""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Optional

from .canonical import canonicalize
from .store import StoredItem

__all__ = ["SQLITE_SCHEMA", "SqliteStore"]

#: The tables. The TypeScript library creates the same ones, so a Node process
#: and a Python process can share one database file.
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS leash_items (
  key     TEXT PRIMARY KEY,
  value   TEXT NOT NULL,
  version INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS leash_record (
  chain TEXT NOT NULL,
  seq   INTEGER NOT NULL,
  entry TEXT NOT NULL,
  PRIMARY KEY (chain, seq)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS leash_meta (
  name  TEXT PRIMARY KEY,
  value INTEGER NOT NULL
) WITHOUT ROWID;
INSERT OR IGNORE INTO leash_meta (name, value) VALUES ('schema', 1);
INSERT OR IGNORE INTO leash_meta (name, value) VALUES ('version', 0);
"""


class SqliteStore:
    """A store in one SQLite file.

    Several threads, and several processes on one machine, can use the same
    file at once.

    Pass a file path, or ``:memory:`` for a database that lives only as long
    as the store. ``busy_timeout_ms`` is how long a write waits for another
    process that is writing (default 5000).
    """

    def __init__(self, path: str, busy_timeout_ms: int = 5000) -> None:
        # One connection, used by one thread at a time. Transactions are opened and closed by hand.
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA busy_timeout = %d" % max(0, int(busy_timeout_ms)))
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL").fetchall()
        self._db.executescript(SQLITE_SCHEMA)

    def _write(self, work: Any) -> Any:
        """Runs the work as one write that no other thread or process can interleave with."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = work()
                self._db.execute("COMMIT")
                return result
            except BaseException:
                try:
                    self._db.execute("ROLLBACK")
                except sqlite3.Error:
                    # The transaction is already gone. The first error is the one to report.
                    pass
                raise

    def _all(self, sql: str, *params: Any) -> list[Any]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    @staticmethod
    def _item(row: Any) -> StoredItem:
        return StoredItem(row[0], json.loads(row[1]), int(row[2]))

    def get(self, key: str) -> Optional[StoredItem]:
        rows = self._all("SELECT key, value, version FROM leash_items WHERE key = ?", key)
        return self._item(rows[0]) if rows else None

    def put(self, key: str, value: dict[str, Any], expected_version: int) -> bool:
        text = canonicalize(value)

        def work() -> bool:
            row = self._db.execute("SELECT version FROM leash_items WHERE key = ?", (key,)).fetchone()
            if (0 if row is None else int(row[0])) != expected_version:
                return False
            self._db.execute("UPDATE leash_meta SET value = value + 1 WHERE name = 'version'")
            version = self._db.execute("SELECT value FROM leash_meta WHERE name = 'version'").fetchone()[0]
            self._db.execute(
                "INSERT OR REPLACE INTO leash_items (key, value, version) VALUES (?, ?, ?)", (key, text, int(version))
            )
            return True

        return self._write(work)

    def delete(self, key: str, expected_version: int) -> bool:
        def work() -> bool:
            cursor = self._db.execute("DELETE FROM leash_items WHERE key = ? AND version = ?", (key, expected_version))
            return cursor.rowcount == 1

        return self._write(work)

    def list(self, prefix: str) -> list[StoredItem]:
        if prefix == "":
            rows = self._all("SELECT key, value, version FROM leash_items")
        elif ord(prefix[-1]) < 0x7F:
            # Keys are compared byte by byte, so the keys with this prefix are exactly those from the
            # prefix up to, and not including, the prefix with its last character raised by one.
            end = prefix[:-1] + chr(ord(prefix[-1]) + 1)
            rows = self._all("SELECT key, value, version FROM leash_items WHERE key >= ? AND key < ?", prefix, end)
        else:
            # Any other prefix: compare the start of every key. substr counts characters and the comparison is exact.
            rows = self._all(
                "SELECT key, value, version FROM leash_items WHERE substr(key, 1, length(?)) = ?", prefix, prefix
            )
        return [self._item(row) for row in rows]

    def append(self, chain: str, seq: int, entry: dict[str, Any]) -> bool:
        text = canonicalize(entry)

        def work() -> bool:
            row = self._db.execute("SELECT MAX(seq) FROM leash_record WHERE chain = ?", (chain,)).fetchone()
            last = 0 if row is None or row[0] is None else int(row[0])
            if last != seq - 1:
                return False
            self._db.execute("INSERT INTO leash_record (chain, seq, entry) VALUES (?, ?, ?)", (chain, seq, text))
            return True

        return self._write(work)

    def head(self, chain: str) -> Optional[dict[str, Any]]:
        rows = self._all("SELECT entry FROM leash_record WHERE chain = ? ORDER BY seq DESC LIMIT 1", chain)
        return json.loads(rows[0][0]) if rows else None

    def read(self, chain: str, from_seq: int, limit: int) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT entry FROM leash_record WHERE chain = ? AND seq >= ? ORDER BY seq LIMIT ?",
            chain,
            max(1, int(from_seq)),
            max(0, int(limit)),
        )
        return [json.loads(row[0]) for row in rows]

    def chains(self) -> list[str]:
        return [row[0] for row in self._all("SELECT DISTINCT chain FROM leash_record ORDER BY chain")]

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
