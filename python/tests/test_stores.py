"""The stores that ship with the kit, and the check for stores of your own."""

from __future__ import annotations

import copy
import sqlite3
import subprocess
import sys
import time

import pytest

from leash_kit import SQLITE_SCHEMA, Leash, MemoryStore, SqliteStore, Store, StoredItem
from leash_kit.testing import check_store

from helpers import WHO, bookkeeper, python_env, setup, together


@pytest.fixture
def new_file(tmp_path):
    count = [0]

    def make() -> str:
        count[0] += 1
        return str(tmp_path / ("store-%d.db" % count[0]))

    return make


class TestMemoryStore:
    def test_keeps_every_rule_a_store_must_keep(self):
        check_store(MemoryStore)

    def test_is_a_store(self):
        assert isinstance(MemoryStore(), Store)
        assert isinstance(SqliteStore(":memory:"), Store)
        assert not isinstance(object(), Store)
        assert StoredItem("k", {"n": 1}, 3) == ("k", {"n": 1}, 3)


class TestSqliteStore:
    def test_keeps_every_rule_a_store_must_keep_in_memory(self):
        check_store(lambda: SqliteStore(":memory:"))

    def test_keeps_every_rule_a_store_must_keep_in_a_file(self, new_file):
        check_store(lambda: SqliteStore(new_file()))

    def test_keeps_what_it_holds_after_it_is_closed_and_opened_again(self, new_file):
        file = new_file()
        first = SqliteStore(file)
        assert first.put("grant/a", {"n": 1}, 0) is True
        assert first.append("acme", 1, {"seq": 1}) is True
        version = first.get("grant/a").version
        first.close()

        with SqliteStore(file) as second:
            assert second.get("grant/a") == StoredItem("grant/a", {"n": 1}, version)
            assert second.head("acme") == {"seq": 1}
            assert second.put("grant/b", {"n": 2}, 0) is True
            assert second.get("grant/b").version != version, "versions keep counting up across restarts"
            assert second.chains() == ["acme"]
        with pytest.raises(sqlite3.ProgrammingError):
            second.get("grant/a")

    def test_lets_two_connections_to_one_file_write_without_stepping_on_each_other(self, new_file):
        file = new_file()
        one = SqliteStore(file)
        two = SqliteStore(file)
        assert one.put("k", {"from": "one"}, 0) is True
        assert two.put("k", {"from": "two"}, 0) is False, "the second connection sees the first one's write"
        item = two.get("k")
        assert item.value == {"from": "one"}
        assert two.put("k", {"from": "two"}, item.version) is True
        assert one.put("k", {"from": "one again"}, item.version) is False

        assert one.append("c", 1, {"seq": 1}) is True
        assert two.append("c", 1, {"seq": 1, "other": True}) is False
        assert two.append("c", 2, {"seq": 2}) is True
        assert one.read("c", 1, 10) == [{"seq": 1}, {"seq": 2}]
        one.close()
        two.close()

    def test_makes_the_tables_the_typescript_library_makes(self, new_file):
        file = new_file()
        SqliteStore(file).close()
        db = sqlite3.connect(file)
        try:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
            assert tables == ["leash_items", "leash_meta", "leash_record"]
            assert dict(db.execute("SELECT name, value FROM leash_meta")) == {"schema": 1, "version": 0}
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        finally:
            db.close()
        assert "CREATE TABLE IF NOT EXISTS leash_items" in SQLITE_SCHEMA
        # Opening a file that is already set up changes nothing in it.
        with SqliteStore(file) as store:
            store.put("k", {"n": 1}, 0)
        with SqliteStore(file) as store:
            assert store.get("k").value == {"n": 1}

    def test_leaves_nothing_half_done_when_a_write_fails(self):
        store = SqliteStore(":memory:")
        store.put("k", {"n": 1}, 0)
        with pytest.raises(TypeError):
            store.put("k", {"n": {1, 2}}, store.get("k").version)
        with pytest.raises(TypeError):
            store.append("c", 1, {"raw": b"bytes"})
        assert store.get("k").value == {"n": 1}
        assert store.head("c") is None
        assert store.put("k", {"n": 2}, store.get("k").version) is True
        store.close()

    def test_holds_the_limits_when_many_threads_call_through_two_connections_to_one_file(self, new_file):
        file = new_file()
        kits = [setup(SqliteStore(file)), setup(SqliteStore(file))]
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
            kit.store.close()

    def test_holds_the_limits_when_several_processes_share_one_file(self, new_file):
        file = new_file()
        store = SqliteStore(file)
        leash = Leash(store)
        grant = leash.grants.create(**bookkeeper(limits=[{"max": 20, "per": "grant"}]))
        code = (
            "import sys\n"
            "from leash_kit import Leash, Principal, SqliteStore\n"
            "leash = Leash(SqliteStore(sys.argv[1]))\n"
            "count = 0\n"
            "for n in range(15):\n"
            "    decision = leash.authorize(Principal('agent-books', 'user-ada'), 'invoices.read', {'n': n, 'who': sys.argv[2]})\n"
            "    if decision.status == 'allowed':\n"
            "        decision.complete()\n"
            "        count += 1\n"
            "print(count)\n"
        )
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", code, file, "worker-%d" % number],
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
        store.close()


class _IgnoresTheVersion(MemoryStore):
    def put(self, key, value, expected_version):
        current = self.get(key)
        return super().put(key, value, 0 if current is None else current.version)


class _ReusesVersions(MemoryStore):
    def __init__(self):
        super().__init__()
        self._counts = {}
        self._values = {}

    def get(self, key):
        if key not in self._values:
            return None
        return StoredItem(key, copy.deepcopy(self._values[key]), self._counts[key])

    def put(self, key, value, expected_version):
        if (self._counts[key] if key in self._values else 0) != expected_version:
            return False
        self._counts[key] = self._counts[key] + 1 if key in self._values else 1
        self._values[key] = copy.deepcopy(value)
        return True

    def delete(self, key, expected_version):
        if key not in self._values or self._counts[key] != expected_version:
            return False
        del self._values[key]
        return True


class _HandsOutWhatItHolds(MemoryStore):
    def __init__(self):
        super().__init__()
        self._held = {}
        self._next = 0

    def get(self, key):
        return StoredItem(key, *self._held[key]) if key in self._held else None

    def put(self, key, value, expected_version):
        if (self._held[key][1] if key in self._held else 0) != expected_version:
            return False
        self._next += 1
        self._held[key] = (value, self._next)
        return True

    def delete(self, key, expected_version):
        if key not in self._held or self._held[key][1] != expected_version:
            return False
        del self._held[key]
        return True


class _ListsLoosely(MemoryStore):
    def list(self, prefix):
        return [item for item in super().list("") if item.key.lower().startswith(prefix.lower())]


class _TakesAnEntryAnywhere(MemoryStore):
    def __init__(self):
        super().__init__()
        self._entries = {}

    def append(self, chain, seq, entry):
        self._entries.setdefault(chain, []).append(copy.deepcopy(entry))
        return True

    def head(self, chain):
        entries = self._entries.get(chain)
        return copy.deepcopy(entries[-1]) if entries else None

    def read(self, chain, from_seq, limit):
        return copy.deepcopy(self._entries.get(chain, [])[from_seq - 1 : from_seq - 1 + limit])


class _LetsSeveralWritersWin(MemoryStore):
    def put(self, key, value, expected_version):
        current = self.get(key)
        version = 0 if current is None else current.version
        time.sleep(0.005)
        if version != expected_version:
            return False
        latest = self.get(key)
        return super().put(key, value, 0 if latest is None else latest.version)


class _BreaksInAThread(MemoryStore):
    def append(self, chain, seq, entry):
        if chain == "race":
            raise OSError("this connection belongs to another thread")
        return super().append(chain, seq, entry)


class _TurnsFlagsIntoNumbers(MemoryStore):
    def get(self, key):
        item = super().get(key)
        if item is None or "flags" not in item.value:
            return item
        return StoredItem(key, dict(item.value, flags=[1, 0, None]), item.version)


class TestCheckStore:
    # A checker that cannot fail proves nothing. Each of these stores breaks one rule on purpose.
    @pytest.mark.parametrize(
        "broken, message",
        [
            (_IgnoresTheVersion, "put must refuse"),
            (_ReusesVersions, "never get the same version twice"),
            (_HandsOutWhatItHolds, "must not change what is stored"),
            (_ListsLoosely, "list must"),
            (_TakesAnEntryAnywhere, "append must refuse"),
            (_LetsSeveralWritersWin, "exactly one must win"),
            (_BreaksInAThread, "usable from several threads at once"),
            (_TurnsFlagsIntoNumbers, "not as numbers"),
        ],
    )
    def test_catches_a_store_that_breaks_a_rule(self, broken, message):
        with pytest.raises(AssertionError, match=message):
            check_store(broken)

    def test_closes_every_store_it_opened_also_when_a_check_fails(self):
        opened = []

        class Counted(MemoryStore):
            def __init__(self):
                super().__init__()
                self.closed = False
                opened.append(self)

            def close(self):
                self.closed = True

        check_store(Counted)
        assert len(opened) == 7 and all(store.closed for store in opened)

        del opened[:]

        class CountedAndBroken(Counted, _ListsLoosely):
            pass

        with pytest.raises(AssertionError):
            check_store(CountedAndBroken)
        assert opened and all(store.closed for store in opened)


class TestTheOrderOfTenants:
    def test_the_memory_store_names_them_in_the_order_the_typescript_one_does(self):
        # By UTF-16 code unit, a character beyond U+FFFF comes before U+FFEE. By code point it comes after.
        store = MemoryStore()
        for name in ["\U0001f600", "\uffee", "b", "a", "", "\ud7ff"]:
            assert store.append(name, 1, {"chain": name})
        assert store.chains() == ["", "a", "b", "\ud7ff", "\U0001f600", "\uffee"]
