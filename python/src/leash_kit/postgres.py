"""A store in a PostgreSQL database, for products that run on more than one server.

This module does not import a database driver. It works with a connection
pool from ``psycopg_pool`` (psycopg 3), which the product creates and owns::

    pip install "leash-kit[postgres]"
"""

from __future__ import annotations

import json
from typing import Any, Optional

from .canonical import canonicalize
from .store import StoredItem

__all__ = ["POSTGRES_SCHEMA", "PostgresStore"]

#: The tables. The TypeScript library creates the same ones, so a Node process
#: and a Python process can share one database.
#:
#: Keys and chain names are compared byte by byte (``COLLATE "C"``), whatever
#: the database's own collation is: capital and small letters are told apart,
#: and a search by prefix can use the index.
POSTGRES_SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS leash_version;
CREATE TABLE IF NOT EXISTS leash_items (
  key     text COLLATE "C" PRIMARY KEY,
  value   text NOT NULL,
  version bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS leash_record (
  chain text COLLATE "C" NOT NULL,
  seq   bigint NOT NULL CHECK (seq >= 1),
  entry text NOT NULL,
  PRIMARY KEY (chain, seq)
);
CREATE TABLE IF NOT EXISTS leash_meta (
  name  text PRIMARY KEY,
  value bigint NOT NULL
);
INSERT INTO leash_meta (name, value) VALUES ('schema', 1) ON CONFLICT (name) DO NOTHING;
"""

# Two servers that start together must not both create the tables. The number is "leashkit" read as a 64-bit integer.
_SETUP = "SELECT pg_advisory_xact_lock(7810756277044996468);" + POSTGRES_SCHEMA
_LAYOUT = "SELECT value FROM leash_meta WHERE name = 'schema'"

_GET = "SELECT key, value, version FROM leash_items WHERE key = %s"
_CREATE = (
    "INSERT INTO leash_items (key, value, version) VALUES (%s, %s, nextval('leash_version')) ON CONFLICT (key) DO NOTHING"
)
_REPLACE = "UPDATE leash_items SET value = %s, version = nextval('leash_version') WHERE key = %s AND version = %s"
_DELETE = "DELETE FROM leash_items WHERE key = %s AND version = %s"
_LIST_ALL = "SELECT key, value, version FROM leash_items"
_LIST_RANGE = "SELECT key, value, version FROM leash_items WHERE key >= %s AND key < %s"
_LIST_START = "SELECT key, value, version FROM leash_items WHERE starts_with(key, %s)"
# One statement: the position is taken only if it is the next one, and the primary key settles a tie.
_APPEND = """INSERT INTO leash_record (chain, seq, entry)
SELECT %(chain)s::text, %(seq)s::bigint, %(entry)s::text
WHERE %(seq)s::bigint = 1 + COALESCE((SELECT MAX(seq) FROM leash_record WHERE chain = %(chain)s::text), 0)
ON CONFLICT (chain, seq) DO NOTHING"""
_HEAD = "SELECT entry FROM leash_record WHERE chain = %s ORDER BY seq DESC LIMIT 1"
_READ = "SELECT entry FROM leash_record WHERE chain = %s AND seq >= %s ORDER BY seq LIMIT %s"
# Steps from one chain name to the next through the index, so that it does not read every entry of the record.
_CHAINS = """WITH RECURSIVE names AS (
  (SELECT chain FROM leash_record ORDER BY chain LIMIT 1)
  UNION ALL
  SELECT (SELECT r.chain FROM leash_record r WHERE r.chain > names.chain ORDER BY r.chain LIMIT 1)
  FROM names WHERE names.chain IS NOT NULL
)
SELECT chain FROM names WHERE chain IS NOT NULL ORDER BY chain"""

# The largest whole number a JSON number holds exactly. The TypeScript library can count no further.
_MAX = 2**53 - 1


def _is_count(value: Any) -> bool:
    """A whole number from 0 up that a JSON number holds exactly. Anything else can be no version and no position."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= _MAX


def _lost_to_another_writer(error: BaseException) -> bool:
    """PostgreSQL reports this when a transaction lost against another one that changed the same row first.

    It happens when the connection runs at the isolation level "repeatable
    read" or "serializable". Nothing was written.
    """
    return getattr(error, "sqlstate", None) == "40001"


def _tuples(cursor: Any) -> Any:
    """Rows as plain tuples, whatever kind of row the pool's connections are set to give."""
    return tuple


class PostgresStore:
    """A store in a PostgreSQL database, for products that run on more than one server.

    Any number of servers, in either language, can share the database.

    Pass a ``ConnectionPool`` from ``psycopg_pool``. The pool stays yours:
    the store does not close it. ::

        from psycopg_pool import ConnectionPool
        from leash_kit import PostgresStore

        pool = ConnectionPool(os.environ["DATABASE_URL"], kwargs={"autocommit": True})
        store = PostgresStore(pool)
        store.setup()

    Every operation is one statement, so ``autocommit`` saves two trips to the
    database on each. Without it the store works the same.

    Connect to the primary, not to a replica: a write must be visible to the
    next read, on whatever server it arrives.
    """

    def __init__(self, pool: Any) -> None:
        if not callable(getattr(pool, "connection", None)):
            raise TypeError("PostgresStore needs a connection pool: a ConnectionPool from psycopg_pool")
        self._pool = pool

    def setup(self) -> None:
        """Creates the tables if they are not there yet.

        Safe to run on every start, and from several servers at once. A
        product that creates its tables in migrations can apply
        ``POSTGRES_SCHEMA`` there and never call this.

        Raises a ``RuntimeError`` when the database cannot hold the kit's data
        as it is: when its encoding is not UTF8, or when the tables were made
        by a later version of the kit with another layout.
        """
        encoding = str(self._rows("SHOW server_encoding")[0][0])
        if encoding != "UTF8":
            raise RuntimeError("leash-kit needs a database with the encoding UTF8, and this one has %s" % encoding)
        with self._pool.connection() as connection:
            # Without parameters the statements go to the database together, as one piece of work.
            connection.execute(_SETUP)
        found = self._rows(_LAYOUT)
        layout = str(found[0][0]) if found else "undefined"
        if layout != "1":
            raise RuntimeError(
                "the leash-kit tables in this database have the layout %s, and this version of leash-kit knows only the layout 1"
                % layout
            )

    def _rows(self, sql: str, params: Any = None) -> list[Any]:
        with self._pool.connection() as connection:
            with connection.cursor(row_factory=_tuples) as cursor:
                cursor.execute(sql, params)
                return cursor.fetchall()

    def _write(self, sql: str, params: Any) -> bool:
        """Runs a write that either changes one row or none, and says which."""
        try:
            # The pool ends the transaction when the block ends, so losing to another writer can show there too.
            with self._pool.connection() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql, params)
                    return cursor.rowcount == 1
        except Exception as error:
            if _lost_to_another_writer(error):
                return False
            raise

    @staticmethod
    def _item(row: Any) -> StoredItem:
        return StoredItem(row[0], json.loads(row[1]), int(row[2]))

    def get(self, key: str) -> Optional[StoredItem]:
        rows = self._rows(_GET, (key,))
        return self._item(rows[0]) if rows else None

    def put(self, key: str, value: dict[str, Any], expected_version: int) -> bool:
        text = canonicalize(value)
        if not _is_count(expected_version):
            return False
        if expected_version == 0:
            return self._write(_CREATE, (key, text))
        return self._write(_REPLACE, (text, key, int(expected_version)))

    def delete(self, key: str, expected_version: int) -> bool:
        if not _is_count(expected_version) or expected_version == 0:
            return False
        return self._write(_DELETE, (key, int(expected_version)))

    def list(self, prefix: str) -> list[StoredItem]:
        if prefix == "":
            rows = self._rows(_LIST_ALL)
        elif ord(prefix[-1]) < 0x7F:
            # Keys are compared byte by byte, so the keys with this prefix are exactly those from the
            # prefix up to, and not including, the prefix with its last character raised by one.
            end = prefix[:-1] + chr(ord(prefix[-1]) + 1)
            rows = self._rows(_LIST_RANGE, (prefix, end))
        else:
            # Any other prefix: compare the start of every key.
            rows = self._rows(_LIST_START, (prefix,))
        return [self._item(row) for row in rows]

    def append(self, chain: str, seq: int, entry: dict[str, Any]) -> bool:
        text = canonicalize(entry)
        if not _is_count(seq) or seq == 0:
            return False
        return self._write(_APPEND, {"chain": chain, "seq": int(seq), "entry": text})

    def head(self, chain: str) -> Optional[dict[str, Any]]:
        rows = self._rows(_HEAD, (chain,))
        return json.loads(rows[0][0]) if rows else None

    def read(self, chain: str, from_seq: int, limit: int) -> list[dict[str, Any]]:
        start = max(1, int(from_seq))
        count = min(_MAX, max(0, int(limit)))
        # A position beyond any entry, or no entries asked for: there is nothing to read.
        if start > _MAX or count == 0:
            return []
        return [json.loads(row[0]) for row in self._rows(_READ, (chain, start, count))]

    def chains(self) -> list[str]:
        return [row[0] for row in self._rows(_CHAINS)]
