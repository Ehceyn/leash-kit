"""The store on PostgreSQL, against a real server. See postgres_server.py for what these tests need."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from conftest import ROOT, load
from leash_kit import POSTGRES_SCHEMA, Leash, PostgresStore, Store, StoredItem
from leash_kit.testing import check_store

import postgres_server  # noqa: F401 - stops the run when the server is required and was not given
from helpers import WHO, bookkeeper, python_env, setup, together
from scenario import run_scenario
from test_scenarios import SCENARIOS, check

#: What docs/stores.md tells a product to grant to the role its servers connect with.
GRANTS = """GRANT USAGE ON SCHEMA public TO leash_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON leash_items TO leash_app;
GRANT SELECT, INSERT ON leash_record TO leash_app;
GRANT USAGE ON SEQUENCE leash_version TO leash_app;
"""


class TestTheRulesOfAStore:
    def test_keeps_every_rule_a_store_must_keep(self, postgres):
        check_store(postgres.store)

    def test_keeps_every_rule_when_the_pool_does_not_commit_by_itself(self, postgres):
        check_store(lambda: postgres.store(autocommit=False))

    @pytest.mark.parametrize("autocommit", [True, False])
    def test_keeps_every_rule_at_the_isolation_level_repeatable_read(self, postgres, autocommit):
        check_store(lambda: postgres.store("-c default_transaction_isolation=repeatable\\ read", autocommit=autocommit))

    @pytest.mark.parametrize("autocommit", [True, False])
    def test_keeps_every_rule_at_the_isolation_level_serializable(self, postgres, autocommit):
        check_store(lambda: postgres.store("-c default_transaction_isolation=serializable", autocommit=autocommit))

    def test_keeps_every_rule_when_the_pool_gives_rows_as_dictionaries(self, postgres):
        from psycopg.rows import dict_row

        check_store(lambda: postgres.store(row_factory=dict_row))

    def test_is_a_store_and_takes_only_a_pool(self, postgres):
        store = postgres.store()
        assert isinstance(store, Store)
        assert isinstance(PostgresStore(store.pool), Store)
        for wrong in [None, "postgres://localhost/db", object()]:
            with pytest.raises(TypeError, match="needs a connection pool"):
                PostgresStore(wrong)


class TestTheTables:
    def test_makes_the_tables_that_the_schema_names_and_compares_keys_byte_by_byte(self, postgres):
        store = postgres.store()
        tables = postgres.run(
            "SELECT c.relname, c.relkind::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = %s AND c.relkind IN ('r', 'S') ORDER BY c.relname",
            (store.schema,),
        )
        assert tables == [("leash_items", "r"), ("leash_meta", "r"), ("leash_record", "r"), ("leash_version", "S")]
        columns = postgres.run(
            "SELECT table_name::text, column_name::text, data_type::text, collation_name::text FROM information_schema.columns"
            " WHERE table_schema = %s ORDER BY table_name, ordinal_position",
            (store.schema,),
        )
        assert [" ".join(part for part in ("%s.%s" % row[:2], row[2], row[3]) if part) for row in columns] == [
            "leash_items.key text C",
            "leash_items.value text",
            "leash_items.version bigint",
            "leash_meta.name text",
            "leash_meta.value bigint",
            "leash_record.chain text C",
            "leash_record.seq bigint",
            "leash_record.entry text",
        ]
        assert postgres.run("SELECT name, value FROM %s.leash_meta" % store.schema) == [("schema", 1)]

    def test_names_the_tables_exactly_as_the_typescript_library_does(self):
        source = ROOT / "typescript" / "src" / "stores" / "postgres.ts"
        if not source.exists():
            pytest.skip("the TypeScript library is not here")
        assert POSTGRES_SCHEMA in source.read_text(encoding="utf-8").replace("\r\n", "\n")

    def test_can_be_set_up_again_and_again_and_by_many_servers_at_once(self, postgres):
        schema = postgres.schema()
        stores = [PostgresStore(postgres.pool(schema)) for _ in range(12)]
        together(12, lambda index: stores[index].setup())
        assert stores[0].put("k", {"n": 1}, 0) is True
        together(12, lambda index: stores[index].setup())
        assert stores[11].get("k").value == {"n": 1}, "setting up again must leave what is stored alone"
        assert postgres.run("SELECT name, value FROM %s.leash_meta" % schema) == [("schema", 1)]

    def test_refuses_tables_with_a_layout_it_does_not_know(self, postgres):
        store = postgres.store()
        assert store.put("k", {"n": 1}, 0) is True
        postgres.run("UPDATE %s.leash_meta SET value = 2 WHERE name = 'schema'" % store.schema)
        with pytest.raises(RuntimeError, match="have the layout 2, and this version of leash-kit knows only the layout 1"):
            PostgresStore(store.pool).setup()
        postgres.run("UPDATE %s.leash_meta SET value = 1 WHERE name = 'schema'" % store.schema)
        PostgresStore(store.pool).setup()
        assert store.get("k").value == {"n": 1}

    def test_works_when_the_tables_were_made_from_the_schema_without_setup(self, postgres):
        schema = postgres.schema()
        pool = postgres.pool(schema)
        with pool.connection() as connection:
            connection.execute(POSTGRES_SCHEMA)
        store = PostgresStore(pool)
        assert store.put("k", {"n": 1}, 0) is True
        assert store.append("", 1, {"seq": 1}) is True
        assert store.chains() == [""]

    def test_lets_an_error_from_the_database_through_when_the_tables_are_not_there(self, postgres):
        import psycopg

        for autocommit in (True, False):
            store = PostgresStore(postgres.pool(postgres.schema(), autocommit=autocommit))
            with pytest.raises(psycopg.errors.UndefinedTable, match="leash_items"):
                store.get("k")
            with pytest.raises(psycopg.errors.UndefinedTable, match="leash_items"):
                store.put("k", {"n": 1}, 0)
            with pytest.raises(psycopg.errors.UndefinedTable, match="leash_record"):
                store.append("c", 1, {"seq": 1})
            # The pool gives the connection out again, and it is fit for use.
            with pytest.raises(psycopg.errors.UndefinedTable, match="leash_record"):
                store.chains()


class TestWhatItHolds:
    def test_keeps_what_it_holds_for_the_next_pool_and_counts_versions_on(self, postgres):
        first = postgres.store()
        assert first.put("grant/a", {"n": 1}, 0) is True
        assert first.append("acme", 1, {"seq": 1}) is True
        version = first.get("grant/a").version
        first.close()

        second = PostgresStore(postgres.pool(first.schema))
        assert second.get("grant/a") == StoredItem("grant/a", {"n": 1}, version)
        assert second.head("acme") == {"seq": 1}
        assert second.put("grant/b", {"n": 2}, 0) is True
        assert second.get("grant/b").version > version, "versions keep counting up"

    def test_lets_two_pools_on_one_database_write_without_stepping_on_each_other(self, postgres):
        one = postgres.store()
        two = PostgresStore(postgres.pool(one.schema, autocommit=False))
        assert one.put("k", {"from": "one"}, 0) is True
        assert two.put("k", {"from": "two"}, 0) is False, "the second pool sees the first one's write"
        item = two.get("k")
        assert item.value == {"from": "one"}
        assert two.put("k", {"from": "two"}, item.version) is True
        assert one.put("k", {"from": "one again"}, item.version) is False

        assert one.append("c", 1, {"seq": 1}) is True
        assert two.append("c", 1, {"seq": 1, "other": True}) is False
        assert two.append("c", 2, {"seq": 2}) is True
        assert one.read("c", 1, 10) == [{"seq": 1}, {"seq": 2}]

    def test_answers_false_for_a_version_or_a_position_that_cannot_be_one(self, postgres):
        store = postgres.store()
        assert store.put("k", {"n": 1}, 0) is True
        version = store.get("k").version
        for odd in [-1, 1.5, float("nan"), float("inf"), 2**53, 2**63, 2**70, True, "1", None]:
            assert store.put("k", {"n": 2}, odd) is False, "put with expected version %r" % (odd,)
            assert store.delete("k", odd) is False, "delete with expected version %r" % (odd,)
            assert store.append("c", odd, {"n": 1}) is False, "append at position %r" % (odd,)
        assert store.delete("k", 0) is False
        assert store.append("c", 0, {"n": 1}) is False
        assert store.get("k") == StoredItem("k", {"n": 1}, version)
        assert store.head("c") is None

        assert store.append("c", 1, {"seq": 1}) is True
        assert store.append("c", 2, {"seq": 2}) is True
        assert store.read("c", -5, 10) == [{"seq": 1}, {"seq": 2}], "a position below 1 reads from the start"
        assert store.read("c", 1.9, 1.9) == [{"seq": 1}]
        assert store.read("c", 1, 2**70) == [{"seq": 1}, {"seq": 2}]
        assert store.read("c", 2, 10) == [{"seq": 2}]
        assert store.read("c", 3, 10) == []
        assert store.read("c", 2**53, 10) == []
        assert store.read("c", 2**70, 10) == []
        assert store.read("c", 1, 0) == []
        assert store.read("c", 1, -3) == []

    def test_leaves_nothing_half_done_when_a_value_cannot_be_written_as_json(self, postgres):
        store = postgres.store(autocommit=False)
        assert store.put("k", {"n": 1}, 0) is True
        version = store.get("k").version
        with pytest.raises(TypeError):
            store.put("k", {"n": {1, 2}}, version)
        with pytest.raises(TypeError):
            store.append("c", 1, {"raw": b"bytes"})
        assert store.get("k") == StoredItem("k", {"n": 1}, version)
        assert store.head("c") is None
        assert store.put("k", {"n": 2}, version) is True

    def test_names_the_chains_in_the_order_of_their_bytes_however_many_entries_they_hold(self, postgres):
        store = postgres.store()
        # By code point, which is the order of the bytes in UTF-8, a character beyond U+FFFF comes after U+FFEE.
        names = ["\U0001f600", "￮", "b", "a", "", "퟿", "B", "tenant/with/slashes", "a%", "a_"]
        for name in names:
            for seq in (1, 2, 3):
                assert store.append(name, seq, {"name": name, "seq": seq}) is True
        expected = ["", "B", "a", "a%", "a_", "b", "tenant/with/slashes", "퟿", "￮", "\U0001f600"]
        assert store.chains() == expected
        plain = postgres.run("SELECT DISTINCT chain FROM %s.leash_record ORDER BY chain" % store.schema)
        assert [row[0] for row in plain] == expected, "the same names as a plain DISTINCT gives"
        assert postgres.store().chains() == [], "a record with no entries has no chains"

    def test_finds_a_prefix_through_the_index(self, postgres):
        store = postgres.store()
        for n in range(300):
            assert store.put("grant/t%d/agent-%d/user" % (n % 7, n), {"n": n}, 0) is True
        assert len(store.list("grant/t3/")) == 43
        assert len(store.list("grant/")) == 300
        # A table this small is read whole, index or not. With that way closed, the plan shows whether the
        # index can serve the question at all: it cannot when the keys are compared by a language's rules.
        with store.pool.connection() as connection:
            with connection.transaction():
                connection.execute("SET LOCAL enable_seqscan = off")
                plan = connection.execute(
                    "EXPLAIN SELECT key, value, version FROM leash_items WHERE key >= 'grant/t3/' AND key < 'grant/t30'"
                ).fetchall()
        text = "\n".join(str(row[0]) for row in plan)
        assert "Index Cond: ((key >= 'grant/t3/'::text) AND (key < 'grant/t30'::text))" in text, text

    def test_finds_the_right_keys_whatever_character_a_prefix_ends_in(self, postgres):
        store = postgres.store()
        keys = ["a", "a}", "a}z", "a~", "a~z", "a\x7f", "a\x7fz", "a\x80", "a\x80z", "a￿", "a￿z", "a\U0001f600", "b"]
        for key in keys:
            assert store.put(key, {"key": key}, 0) is True, repr(key)
        for prefix in ["a", "a}", "a~", "a\x7f", "a\x80", "a￿", "a\U0001f600", "b", "c", "~", "\x7f"]:
            found = sorted(item.key for item in store.list(prefix))
            assert found == sorted(key for key in keys if key.startswith(prefix)), "the prefix %r" % prefix


class TestTheKitOnPostgres:
    def test_works_for_a_role_that_may_only_read_and_add_to_the_record(self, postgres):
        import psycopg

        owner = postgres.store()
        role = postgres.role()
        with owner.pool.connection() as connection:
            connection.execute(GRANTS.replace("public", owner.schema).replace("leash_app", role))
        pool = postgres.pool(owner.schema, user=role)
        kit = setup(PostgresStore(pool))
        kit.leash.grants.create(**bookkeeper(limits=[{"max": 3, "per": "grant"}]))
        allowed = 0
        for n in range(5):
            decision = kit.leash.authorize(WHO, "invoices.read", {"n": n})
            if decision.status == "allowed":
                allowed += 1
                decision.complete()
        assert allowed == 3
        assert kit.errors == []
        assert kit.leash.record.verify().ok is True

        for statement in ["UPDATE leash_record SET entry = '{}' WHERE seq = 1", "DELETE FROM leash_record", "TRUNCATE leash_record"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
                with pool.connection() as connection:
                    connection.execute(statement)
        # The role cannot make the tables: setting up is for the role that owns them.
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            PostgresStore(pool).setup()
        assert kit.leash.record.verify().ok is True

    def test_the_guide_shows_the_grants_that_this_test_runs(self):
        guide = ROOT / "docs" / "stores.md"
        if not guide.exists():
            pytest.skip("the guide is not here")
        assert GRANTS in guide.read_text(encoding="utf-8").replace("\r\n", "\n")

    @pytest.mark.parametrize("autocommit", [True, False])
    def test_holds_a_limit_when_many_threads_call_through_two_pools(self, postgres, autocommit):
        first = postgres.store(autocommit=autocommit)
        kits = [setup(first), setup(PostgresStore(postgres.pool(first.schema, autocommit=autocommit)))]
        # Each kit counts its own ids in tests; real ids are random. Keep the two apart.
        kits[1]._id = 1_000_000
        grant = kits[0].leash.grants.create(**bookkeeper(limits=[{"max": 25, "per": "grant"}]))

        def call(index: int) -> int:
            leash = kits[index % 2].leash
            count = 0
            for n in range(8):
                decision = leash.authorize(WHO, "invoices.read", {"thread": index, "n": n})
                if decision.status == "allowed":
                    decision.complete()
                    count += 1
            return count

        counts = together(8, call)
        assert sum(counts) == 25
        assert kits[1].leash.grants.usage(grant.id)[0].used == 25
        result = kits[0].leash.record.verify()
        assert (result.ok, result.checked) == (True, 1 + 64 + 25)
        types = kits[1].types()
        assert (types.count("action.allowed"), types.count("action.denied"), types.count("action.completed")) == (25, 39, 25)
        for kit in kits:
            assert kit.errors == []

    def test_holds_a_limit_when_several_processes_share_one_database(self, postgres):
        store = postgres.store()
        leash = Leash(store)
        grant = leash.grants.create(**bookkeeper(limits=[{"max": 20, "per": "grant"}]))
        code = (
            "import sys\n"
            "from psycopg_pool import ConnectionPool\n"
            "from leash_kit import Leash, PostgresStore, Principal\n"
            "pool = ConnectionPool(sys.argv[1], kwargs={'autocommit': True}, open=True)\n"
            "leash = Leash(PostgresStore(pool))\n"
            "count = 0\n"
            "for n in range(15):\n"
            "    decision = leash.authorize(Principal('agent-books', 'user-ada'), 'invoices.read', {'n': n, 'who': sys.argv[2]})\n"
            "    if decision.status == 'allowed':\n"
            "        decision.complete()\n"
            "        count += 1\n"
            "pool.close()\n"
            "print(count)\n"
        )
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", code, postgres.address(store.schema), "worker-%d" % number],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=python_env(),
            )
            for number in range(3)
        ]
        counts = []
        for worker in workers:
            out, err = worker.communicate(timeout=180)
            assert worker.returncode == 0, err.decode("utf-8", "replace")
            counts.append(int(out.decode("utf-8").strip()))
        assert sum(counts) == 20, counts
        assert leash.grants.usage(grant.id)[0].used == 20
        result = leash.record.verify()
        assert (result.ok, result.checked) == (True, 1 + 45 + 20)

    def test_an_approval_lets_one_call_through_when_many_threads_make_it_at_once(self, postgres):
        store = postgres.store()
        kits = [setup(store), setup(PostgresStore(postgres.pool(store.schema)))]
        kits[1]._id = 1_000_000
        kits[0].leash.grants.create(**bookkeeper())
        call = {"amount": 900, "to": "Acme Ltd"}
        asked = kits[0].leash.authorize(WHO, "payments.create", call)
        assert asked.status == "pending"
        kits[1].leash.approvals.approve(asked.approval.id, by="user-ada")

        def make_the_call(index: int) -> str:
            decision = kits[index % 2].leash.authorize(WHO, "payments.create", call)
            if decision.status == "allowed":
                decision.complete()
            return decision.status

        statuses = together(8, make_the_call)
        # The yes is for one call. Each of the others asks a person again.
        assert sorted(statuses) == ["allowed"] + ["pending"] * 7, statuses
        assert kits[0].types().count("action.allowed") == 1
        assert kits[0].leash.record.verify().ok is True
        for kit in kits:
            assert kit.errors == []

    def test_serves_async_callers_without_holding_the_event_loop(self, postgres):
        kit = setup(postgres.store())
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "grant"}]))

        async def one(n: int) -> bool:
            decision = await kit.leash.authorize_async(WHO, "invoices.read", {"n": n})
            if decision.status != "allowed":
                return False
            await decision.complete_async()
            return True

        async def main() -> list[bool]:
            return list(await asyncio.gather(*(one(n) for n in range(12))))

        assert asyncio.run(main()).count(True) == 5
        assert kit.leash.grants.usage(grant.id)[0].used == 5
        assert kit.leash.record.verify().ok is True
        assert kit.errors == []

    @pytest.mark.parametrize("name", SCENARIOS)
    def test_gives_every_answer_record_line_and_stored_item_of_a_scenario(self, postgres, name):
        scenario = load(name)
        check(scenario, run_scenario(scenario, postgres.store()))

    def test_runs_a_scenario_when_the_pool_does_not_commit_by_itself(self, postgres):
        scenario = load("scenario-bookkeeping.json")
        check(scenario, run_scenario(scenario, postgres.store("-c default_transaction_isolation=serializable", autocommit=False)))
