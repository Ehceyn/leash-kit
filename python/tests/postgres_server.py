"""Shared by the tests that need a PostgreSQL server.

Give the server's address in the environment variable
``LEASH_KIT_POSTGRES_URL``, for example
``postgres://postgres@127.0.0.1:5432/postgres``. The role must be allowed to
create schemas and roles: every test works in schemas of its own, which are
dropped afterwards. Without the variable those tests are skipped, unless
``LEASH_KIT_REQUIRE_POSTGRES`` is set: then its absence is an error.
"""

from __future__ import annotations

import os
import secrets
import threading
import urllib.parse
from typing import Any, Optional

from leash_kit import PostgresStore

URL = os.environ.get("LEASH_KIT_POSTGRES_URL")

if URL is None and os.environ.get("LEASH_KIT_REQUIRE_POSTGRES"):
    # Where these tests must run (the project's own CI), a silent skip would hide that they did not.
    raise RuntimeError("LEASH_KIT_REQUIRE_POSTGRES is set, and LEASH_KIT_POSTGRES_URL is not")


class Fresh(PostgresStore):
    """A store whose pool belongs to the test: closing the store closes the pool."""

    def __init__(self, pool: Any, schema: str) -> None:
        super().__init__(pool)
        self.pool = pool
        self.schema = schema

    def close(self) -> None:
        self.pool.close()


class Server:
    """A PostgreSQL server to test against. Everything made through it is removed by ``clean_up``."""

    def __init__(self, url: str) -> None:
        import psycopg

        self.url = url
        self._db = psycopg.connect(url, autocommit=True)
        self._lock = threading.Lock()
        self._pools: list[Any] = []
        self._schemas: list[str] = []
        self._roles: dict[str, str] = {}

    def run(self, sql: str, params: Any = None) -> list[Any]:
        """Runs a statement as the role the tests were given, and returns its rows."""
        with self._lock:
            cursor = self._db.execute(sql, params)
            return cursor.fetchall() if cursor.description is not None else []

    def schema(self) -> str:
        """A new, empty schema."""
        name = "leash_test_" + secrets.token_hex(6)
        self.run("CREATE SCHEMA " + name)
        self._schemas.append(name)
        return name

    def role(self) -> str:
        """A new role that can log in and may do nothing yet."""
        name = "leash_app_" + secrets.token_hex(6)
        # A password, for servers that ask every role for one.
        password = secrets.token_hex(12)
        self.run("CREATE ROLE %s LOGIN PASSWORD '%s'" % (name, password))
        self._roles[name] = password
        return name

    def address(self, schema: str, settings: str = "", user: Optional[str] = None) -> str:
        """The server's address for connections that see only one schema. Both libpq and Node's pg can read it.

        ``settings`` are further "-c name=value" settings for the connection. ``user`` is a role made by ``role``.
        """
        parts = urllib.parse.urlsplit(self.url)
        query = [(name, value) for name, value in urllib.parse.parse_qsl(parts.query) if name != "options"]
        query.append(("options", ("-c search_path=%s %s" % (schema, settings)).strip()))
        place = parts.netloc
        if user is not None:
            place = "%s:%s@%s" % (user, self._roles[user], parts.netloc.rpartition("@")[2])
        return urllib.parse.urlunsplit(
            (parts.scheme, place, parts.path, urllib.parse.urlencode(query, quote_via=urllib.parse.quote), "")
        )

    def pool(self, schema: str, settings: str = "", user: Optional[str] = None, autocommit: bool = True, **connect: Any) -> Any:
        """A connection pool on one schema. ``connect`` goes to every connection it opens."""
        from psycopg_pool import ConnectionPool

        pool = ConnectionPool(
            self.address(schema, settings, user),
            min_size=1,
            max_size=10,
            kwargs=dict(connect, autocommit=autocommit),
            open=True,
        )
        self._pools.append(pool)
        return pool

    def store(self, settings: str = "", autocommit: bool = True, **connect: Any) -> Fresh:
        """A store on a schema of its own, with the tables made."""
        schema = self.schema()
        store = Fresh(self.pool(schema, settings, autocommit=autocommit, **connect), schema)
        store.setup()
        return store

    def clean_up(self) -> None:
        for pool in self._pools:
            pool.close()
        for schema in self._schemas:
            self.run("DROP SCHEMA IF EXISTS %s CASCADE" % schema)
        for role in self._roles:
            # A role holds privileges until they are taken back, and cannot be dropped before.
            self.run("DROP OWNED BY %s" % role)
            self.run("DROP ROLE IF EXISTS %s" % role)
        self._db.close()
