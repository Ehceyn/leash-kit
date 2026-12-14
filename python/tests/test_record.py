"""The record: writing it, reading it, and checking that nobody changed it."""

from __future__ import annotations

import copy
import datetime
import decimal
import json

import pytest

from leash_kit import GENESIS, Checkpoint, LeashError, MemoryStore, RecordLog, Verifier, VerifyProblem, verify_entries
from leash_kit import record as record_module
from leash_kit.canonical import canonicalize, sha256
from leash_kit.record import hash_entry, read_key

from helpers import fails, together

KEY = "a secret that is long enough"
UTC = datetime.timezone.utc


def raise_it(error, context):
    raise error


def make_log(key=None, store=None, on_record=None):
    store = MemoryStore() if store is None else store
    state = {"tick": -1, "id": 0}

    def now():
        state["tick"] += 1
        return datetime.datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC) + datetime.timedelta(seconds=state["tick"])

    def make_id(prefix):
        state["id"] += 1
        return "%s%04d" % (prefix, state["id"])

    return RecordLog(store, now, raise_it, key=read_key(key), make_id=make_id, on_record=on_record)


def fill(log, count, chain=""):
    return [
        log.append(
            chain,
            {
                "type": "action.denied",
                "agent": "agent-1",
                "user": "user-1",
                "action": "pay",
                "input": {"n": n, "amount": 199.99},
            },
        )
        for n in range(1, count + 1)
    ]


def problems(result):
    return [problem.to_dict() for problem in result.problems]


class TestTheRecord:
    def test_numbers_entries_from_1_and_links_each_to_the_one_before(self):
        entries = fill(make_log(), 3)
        assert [entry["seq"] for entry in entries] == [1, 2, 3]
        assert entries[0]["prev"] == GENESIS
        assert entries[1]["prev"] == entries[0]["hash"]
        assert entries[2]["prev"] == entries[1]["hash"]
        assert [entry["id"] for entry in entries] == ["ev_0001", "ev_0002", "ev_0003"]
        assert entries[0] == {
            "v": 1,
            "chain": "",
            "seq": 1,
            "id": "ev_0001",
            "time": "2026-12-11T10:00:00.000Z",
            "type": "action.denied",
            "agent": "agent-1",
            "user": "user-1",
            "action": "pay",
            "input": {"n": 1, "amount": 199.99},
            "prev": GENESIS,
            "alg": "sha256",
            "hash": entries[0]["hash"],
        }
        assert GENESIS == "0" * 64

    def test_hashes_the_canonical_form_of_everything_but_the_hash_itself(self):
        (entry,) = fill(make_log(), 1)
        body = {name: value for name, value in entry.items() if name != "hash"}
        assert entry["hash"] == sha256(canonicalize(body))
        assert hash_entry(entry) == entry["hash"]
        # The same entry, written by the TypeScript library, has this hash.
        assert entry["hash"] == sha256(
            '{"action":"pay","agent":"agent-1","alg":"sha256","chain":"","id":"ev_0001","input":{"amount":199.99,"n":1},'
            '"prev":"' + GENESIS + '","seq":1,"time":"2026-12-11T10:00:00.000Z","type":"action.denied","user":"user-1","v":1}'
        )

    def test_keeps_a_separate_chain_for_each_tenant(self):
        log = make_log()
        fill(log, 2, "acme")
        fill(log, 1, "globex")
        assert log.tenants() == ["acme", "globex"]
        assert len(log.read(tenant_id="acme")) == 2
        assert log.read(tenant_id="globex")[0]["seq"] == 1
        assert log.read(tenant_id="globex")[0]["chain"] == "globex"
        assert log.read() == []
        assert log.verify("acme").chain == "acme"
        assert log.checkpoint("globex").seq == 1
        assert log.checkpoint() is None

    def test_drops_fields_that_are_none_and_cleans_what_it_is_given(self):
        log = make_log()
        entry = log.append(
            "",
            {
                "type": "action.denied",
                "agent": "a",
                "tenant": None,
                "input": {
                    "when": datetime.datetime(1970, 1, 1, tzinfo=UTC),
                    "big": 10**20,
                    "exact": decimal.Decimal("0.5"),
                    "pair": (1, 2),
                    "nothing": None,
                    "bad": float("nan"),
                },
            },
        )
        assert "tenant" not in entry
        assert entry["input"] == {
            "when": "1970-01-01T00:00:00+00:00",
            "big": 1e20,
            "exact": 0.5,
            "pair": [1, 2],
            "nothing": None,
            "bad": None,
        }
        assert log.verify().ok
        assert log.read()[0] == entry
        # A number that JSON would not hold exactly is not written down as some other number.
        with pytest.raises(TypeError, match="beyond what a JSON number holds exactly"):
            log.append("", {"type": "action.denied", "input": {"odd": 10**20 + 1}})
        assert len(log.read()) == 1

    def test_stops_at_the_number_of_entries_asked_for_read_as_a_list_or_one_at_a_time(self):
        log = make_log()
        fill(log, 7)
        assert [entry["seq"] for entry in log.entries(limit=2)] == [1, 2]
        assert [entry["seq"] for entry in log.entries(limit=2, from_seq=5)] == [5, 6]
        assert list(log.entries(limit=0)) == []
        assert [entry["seq"] for entry in log.entries()] == [1, 2, 3, 4, 5, 6, 7]
        assert [entry["seq"] for entry in log.read(limit=3)] == [1, 2, 3]
        assert [entry["seq"] for entry in log.read(3)] == [1, 2, 3]
        assert log.read(limit=0) == []

    def test_keeps_an_input_that_is_the_json_value_null(self):
        log = make_log()
        with_null = log.append("", {"type": "action.denied", "agent": "a", "input": None})
        without = log.append("", {"type": "action.denied", "agent": "a"})
        assert "input" in with_null and with_null["input"] is None
        assert "input" not in without
        assert list(with_null)[-4:] == ["input", "prev", "alg", "hash"]
        assert log.read() == [with_null, without]
        assert log.verify().ok

    def test_refuses_what_cannot_be_written_as_json_and_writes_nothing(self):
        log = make_log()
        with pytest.raises(TypeError):
            log.append("", {"type": "action.denied", "input": {"raw": b"bytes"}})
        with pytest.raises(TypeError):
            log.append("", {"type": "action.denied", "input": {1: "a key that is not text"}})
        assert log.read() == []
        assert log.checkpoint() is None

    def test_hands_every_new_entry_to_on_record_and_survives_on_record_failing(self):
        seen = []
        errors = []

        def on_record(entry):
            seen.append(entry["seq"])
            entry["agent"] = "changed by the listener"
            if entry["seq"] == 2:
                raise RuntimeError("listener broke")

        log = RecordLog(
            MemoryStore(),
            lambda: datetime.datetime.now(UTC),
            lambda error, context: errors.append((str(error), context)),
            on_record=on_record,
        )
        entries = fill(log, 3)
        assert seen == [1, 2, 3]
        assert errors == [("listener broke", "on_record")]
        assert [entry["agent"] for entry in entries] == ["agent-1"] * 3, "the listener gets a copy"
        assert log.verify().ok

    def test_makes_its_own_ids_when_none_are_given(self):
        log = RecordLog(MemoryStore(), lambda: datetime.datetime.now(UTC), raise_it)
        first, second = fill(log, 2)
        assert first["id"].startswith("ev_") and len(first["id"]) > 12
        assert first["id"] != second["id"]

    def test_reads_with_filters(self):
        log = make_log()
        log.append("", {"type": "grant.created", "agent": "a1", "grant": "g1"})
        log.append("", {"type": "action.denied", "agent": "a2", "grant": "g2"})
        log.append("", {"type": "action.allowed", "agent": "a1", "grant": "g1"})
        log.append("", {"type": "action.completed", "agent": "a1", "grant": "g1"})

        def seqs(**query):
            return [entry["seq"] for entry in log.read(**query)]

        assert seqs() == [1, 2, 3, 4]
        assert seqs(agent_id="a1") == [1, 3, 4]
        assert seqs(grant_id="g2") == [2]
        assert seqs(types=["action.allowed", "action.denied"]) == [2, 3]
        assert seqs(types=iter(["action.allowed"])) == [3]
        assert seqs(types=[]) == []
        assert seqs(from_seq=3) == [3, 4]
        assert seqs(from_seq=0) == [1, 2, 3, 4]
        assert seqs(from_seq=9) == []
        assert seqs(limit=2) == [1, 2]
        assert seqs(limit=0) == []
        assert seqs(limit=2, agent_id="a1", from_seq=2) == [3, 4]
        assert seqs(since="2026-12-11T10:00:01Z") == [2, 3, 4]
        assert seqs(
            since=datetime.datetime(2026, 12, 11, 10, 0, 1, tzinfo=UTC), until="2026-12-11T11:00:03+01:00"
        ) == [2, 3]
        assert [entry["seq"] for entry in log.entries(agent_id="a1")] == [1, 3, 4]
        with fails("invalid_request", "since"):
            seqs(since="yesterday")
        with fails("invalid_request", "until"):
            seqs(until=datetime.datetime(2026, 12, 11))
        with pytest.raises(TypeError):
            seqs(agentId="a1")

    def test_reads_and_checks_records_longer_than_one_page(self):
        log = make_log()
        fill(log, 1203)
        entries = log.read()
        assert len(entries) == 1203
        assert entries[-1]["seq"] == 1203
        assert [entry["seq"] for entry in log.read(from_seq=499, limit=4)] == [499, 500, 501, 502]
        assert len(log.read(from_seq=1000)) == 204
        result = log.verify()
        assert [result.ok, result.checked, result.first_seq, result.head.seq] == [True, 1203, 1, 1203]
        lines = list(log.export())
        assert len(lines) == 1203
        assert all(line.endswith("\n") and line.count("\n") == 1 for line in lines)
        assert verify_entries(json.loads(line) for line in lines).ok
        assert lines[0] == canonicalize(entries[0]) + "\n"

    def test_gives_each_of_several_writers_its_own_position(self):
        log = make_log()
        written = together(40, lambda n: log.append("", {"type": "action.denied", "agent": "a%d" % n}))
        assert sorted(entry["seq"] for entry in written) == list(range(1, 41))
        result = log.verify()
        assert [result.ok, result.checked] == [True, 40]
        assert sorted(entry["agent"] for entry in log.read()) == sorted("a%d" % n for n in range(40))

    def test_gives_up_without_writing_when_the_store_never_accepts(self, monkeypatch):
        pauses = []
        monkeypatch.setattr(record_module.time, "sleep", pauses.append)
        store = MemoryStore()
        tries = []

        def never(chain, seq, entry):
            tries.append(seq)
            return False

        store.append = never  # type: ignore[method-assign]
        log = RecordLog(store, lambda: datetime.datetime.now(UTC), lambda error, context: None)
        with fails("conflict", "Nothing was recorded"):
            log.append("", {"type": "action.denied"})
        assert tries == [1] * 100
        assert len(pauses) == 97 and all(0 <= pause <= 0.05 for pause in pauses)
        assert store.head("") is None

    def test_does_not_build_on_a_last_entry_it_cannot_read(self):
        store = MemoryStore()
        store.head = lambda chain: {"seq": "7", "hash": "x"}  # type: ignore[method-assign]
        log = RecordLog(store, lambda: datetime.datetime.now(UTC), raise_it)
        with fails("store", "not in the expected form"):
            log.append("", {"type": "action.denied"})


class TestCheckingTheRecord:
    def test_passes_an_untouched_record_and_reports_its_last_entry(self):
        log = make_log()
        entries = fill(log, 5)
        result = verify_entries(entries)
        assert result.to_dict() == {
            "ok": True,
            "chain": "",
            "checked": 5,
            "firstSeq": 1,
            "problems": [],
            "head": {"seq": 5, "hash": entries[4]["hash"]},
        }
        assert (result.ok, result.checked, result.first_seq, result.problems) == (True, 5, 1, [])
        assert result.head == Checkpoint(5, entries[4]["hash"])
        assert log.verify() == result
        assert log.checkpoint() == Checkpoint(5, entries[4]["hash"])
        assert log.checkpoint().to_dict() == {"seq": 5, "hash": entries[4]["hash"]}

    def test_passes_an_empty_record(self):
        log = make_log()
        result = log.verify()
        assert result.to_dict() == {"ok": True, "chain": "", "checked": 0, "firstSeq": 0, "problems": []}
        assert result.head is None
        assert log.checkpoint() is None
        assert verify_entries([]).ok

    def test_notices_a_changed_entry(self):
        entries = copy.deepcopy(fill(make_log(), 5))
        entries[2]["input"]["amount"] = 1.99
        result = verify_entries(entries)
        assert result.ok is False
        assert result.problems == [VerifyProblem(3, "the hash does not match the content: the entry was changed")]

    def test_notices_a_changed_entry_whose_hash_was_recomputed(self):
        entries = copy.deepcopy(fill(make_log(), 5))
        entries[2]["input"]["amount"] = 1.99
        entries[2]["hash"] = hash_entry(entries[2])
        assert problems(verify_entries(entries)) == [
            {
                "seq": 4,
                "problem": "the entry does not point at the entry before it: something was changed, removed or inserted",
            }
        ]

    def test_notices_a_change_in_the_stored_record(self):
        store = MemoryStore()
        log = make_log(store=store)
        fill(log, 3)
        store._chains[""][1] = store._chains[""][1].replace('"amount":199.99', '"amount":1.99')
        result = log.verify()
        assert problems(result) == [{"seq": 2, "problem": "the hash does not match the content: the entry was changed"}]
        del store._chains[""][1]
        assert log.verify().ok is False

    def test_notices_a_removed_entry_an_inserted_entry_and_entries_out_of_order(self):
        entries = copy.deepcopy(fill(make_log(), 5))

        removed = [entries[0], entries[1], entries[3], entries[4]]
        assert problems(verify_entries(removed)) == [
            {"seq": 4, "problem": "position 3 was expected here: an entry is missing, repeated or out of order"},
            {
                "seq": 4,
                "problem": "the entry does not point at the entry before it: something was changed, removed or inserted",
            },
        ]

        repeated = [entries[0], entries[1], entries[1], entries[2]]
        assert verify_entries(repeated).ok is False

        swapped = [entries[0], entries[2], entries[1], entries[3]]
        assert verify_entries(swapped).ok is False

        forged = dict(entries[1], seq=2, id="ev_forged", agent="someone-else")
        forged["hash"] = hash_entry(forged)
        assert verify_entries([entries[0], forged, entries[2]]).ok is False

    def test_notices_any_single_field_that_was_altered_added_or_removed(self):
        entries = fill(make_log(), 3)
        for name in ["seq", "id", "time", "type", "agent", "user", "action", "prev", "chain", "v"]:
            changed = copy.deepcopy(entries)
            changed[1][name] = 99 if name in ("seq", "v") else "%sx" % changed[1][name]
            assert verify_entries(changed).ok is False, 'a changed "%s" must be noticed' % name
        added = copy.deepcopy(entries)
        added[1]["approval"] = "ap_sneaked_in"
        assert verify_entries(added).ok is False
        dropped = copy.deepcopy(entries)
        del dropped[1]["agent"]
        assert verify_entries(dropped).ok is False
        for name in ["chain", "v", "alg", "prev", "hash", "seq"]:
            missing = copy.deepcopy(entries)
            del missing[1][name]
            assert verify_entries(missing).ok is False, 'a missing "%s" must be noticed' % name

    def test_tells_true_from_1_and_whole_floats_from_other_numbers(self):
        entries = fill(make_log(), 2)
        as_true = copy.deepcopy(entries)
        as_true[0]["v"] = True
        assert problems(verify_entries(as_true))[0] == {
            "seq": 1,
            "problem": "the entry has an unknown format version (true)",
        }
        position_true = copy.deepcopy(entries)
        position_true[0]["seq"] = True
        assert problems(verify_entries(position_true))[0] == {
            "seq": 0,
            "problem": 'the entry has no valid position ("seq")',
        }
        # A file read by another JSON reader may hold 1.0 where this one writes 1: the same number.
        as_floats = copy.deepcopy(entries)
        for entry in as_floats:
            entry["seq"] = float(entry["seq"])
            entry["v"] = 1.0
        assert verify_entries(as_floats).ok
        fraction = copy.deepcopy(entries)
        fraction[1]["seq"] = 2.5
        assert verify_entries(fraction).ok is False

    def test_cannot_tell_on_its_own_that_entries_were_cut_off_the_end_a_checkpoint_can(self):
        log = make_log()
        entries = fill(log, 5)
        checkpoint = Checkpoint(5, entries[4]["hash"])
        cut = entries[:3]
        assert verify_entries(cut).ok is True
        assert problems(verify_entries(cut, expect=checkpoint)) == [
            {
                "seq": 0,
                "problem": "the record ends at position 3, before the checkpoint at 5: entries were removed from the end",
            }
        ]
        assert verify_entries(entries, expect=checkpoint).ok is True
        assert verify_entries(entries, expect=checkpoint.to_dict()).ok is True
        assert log.verify(expect=checkpoint).ok is True
        assert log.verify(expect={"seq": 9, "hash": entries[4]["hash"]}).ok is False
        assert problems(verify_entries(entries[2:4], expect=Checkpoint(2, entries[1]["hash"])))[-1] == {
            "seq": 0,
            "problem": "the entries do not include the checkpoint's position 2",
        }
        for bad in ["5:abc", 5, {"seq": "5", "hash": "x"}, {"seq": True, "hash": "x"}, {"seq": 5}]:
            with fails("invalid_request", "expect must be a checkpoint"):
                verify_entries(entries, expect=bad)
        with fails("invalid_request", "after must be a checkpoint"):
            Verifier(after="x")

    def test_notices_with_a_checkpoint_a_record_that_was_rewritten_from_start_to_end(self):
        entries = fill(make_log(), 4)
        checkpoint = Checkpoint(4, entries[3]["hash"])

        # Someone who can write to the store builds a different, internally consistent history.
        rewritten = make_log()
        rewritten.append(
            "", {"type": "action.denied", "agent": "agent-1", "user": "user-1", "action": "pay", "input": {"n": 1, "amount": 0.01}}
        )
        forged = rewritten.read() + fill(rewritten, 3)
        assert verify_entries(forged).ok is True, "without a checkpoint the forgery looks fine: the limit of a hash chain"
        assert problems(verify_entries(forged, expect=checkpoint)) == [
            {
                "seq": 4,
                "problem": "the entry differs from the checkpoint: the record was rewritten after the checkpoint was taken",
            }
        ]

    def test_checks_a_slice_only_as_far_as_it_can(self):
        entries = fill(make_log(), 6)
        part = entries[3:]
        result = verify_entries(part)
        assert problems(result) == [
            {
                "seq": 4,
                "problem": "the entries start at position 4, so their link to the entries before them was not checked",
            }
        ]
        assert (result.first_seq, result.checked, result.head.seq) == (4, 3, 6)
        assert verify_entries(part, after=Checkpoint(3, entries[2]["hash"])).ok is True
        assert verify_entries(part, after={"seq": 3, "hash": entries[2]["hash"]}).ok is True
        assert problems(verify_entries(part, after=Checkpoint(3, entries[1]["hash"]))) == [
            {"seq": 4, "problem": 'the entry does not follow the checkpoint given as "after"'}
        ]

    def test_reports_what_is_not_an_entry_at_all(self):
        assert verify_entries(["text"]).ok is False
        assert verify_entries([None]).ok is False
        assert verify_entries([{"seq": "one"}]).ok is False
        assert verify_entries([{"v": 1, "chain": "", "seq": 1, "prev": GENESIS, "alg": "md5", "hash": "f" * 64}]).ok is False
        assert verify_entries([{"v": 2, "chain": "", "seq": 1, "prev": GENESIS, "alg": "sha256", "hash": "f" * 64}]).ok is False
        assert problems(verify_entries(["text", 5])) == [
            {"seq": 1, "problem": "the entry is not a JSON object"},
            {"seq": 1, "problem": "the entry is not a JSON object"},
        ]
        result = verify_entries([{"v": 1, "chain": "", "seq": 1, "prev": GENESIS, "hash": "f" * 64}])
        assert problems(result) == [{"seq": 1, "problem": "the entry uses an unknown hash method (undefined)"}]
        two = fill(make_log(), 2)
        mixed = [two[0], dict(two[1], chain="other")]
        mixed[1]["hash"] = hash_entry(mixed[1])
        assert problems(verify_entries(mixed)) == [{"seq": 2, "problem": "the entry belongs to a different record"}]

    def test_reports_an_entry_that_cannot_be_hashed_instead_of_failing(self):
        (entry,) = fill(make_log(), 1)
        broken = dict(entry, input={"text": "half a pair \ud800"})
        assert problems(verify_entries([broken])) == [
            {"seq": 1, "problem": "the entry cannot be hashed: it holds something that is not plain JSON"}
        ]
        deep: dict = {}
        level = deep
        for _ in range(200):
            level["in"] = {}
            level = level["in"]
        assert verify_entries([dict(entry, input=deep)]).ok is False

    def test_lists_at_most_twenty_problems_and_says_how_many_more_there_are(self):
        entries = copy.deepcopy(fill(make_log(), 30))
        for entry in entries:
            entry["agent"] = "changed"
        result = verify_entries(entries)
        assert len(result.problems) == 21
        assert result.problems[-1] == VerifyProblem(0, "10 further problems are not listed")

    def test_checks_one_entry_at_a_time(self):
        entries = fill(make_log(), 3)
        verifier = Verifier()
        for entry in entries:
            verifier.add(entry)
        assert verifier.finish() == verify_entries(entries)
        assert verify_entries(iter(entries)).ok


class TestARecordWrittenWithAKey:
    def test_signs_every_entry_and_checks_only_with_the_same_key(self):
        log = make_log(key=KEY)
        entries = fill(log, 3)
        assert all(entry["alg"] == "hmac-sha256" for entry in entries)
        assert log.verify().ok is True
        assert verify_entries(entries, key=KEY).ok is True
        assert verify_entries(entries, key=KEY.encode("utf-8")).ok is True
        assert verify_entries(entries, key=bytearray(KEY.encode("utf-8"))).ok is True

        wrong_key = verify_entries(entries, key="another secret, also long enough")
        assert wrong_key.ok is False
        assert wrong_key.problems[0].problem == "the hash does not match the content: the entry was changed"

        no_key = verify_entries(entries)
        assert no_key.ok is False
        assert no_key.problems[0].problem == "the entry is signed with a key, and no key was given to check it with"

    def test_cannot_be_rewritten_by_someone_who_lacks_the_key(self):
        entries = copy.deepcopy(fill(make_log(key=KEY), 3))
        # The forger rewrites the whole record with plain hashes, which need no key.
        prev = GENESIS
        for entry in entries:
            entry["input"]["amount"] = 0.01
            entry["alg"] = "sha256"
            entry["prev"] = prev
            entry["hash"] = hash_entry(entry)
            prev = entry["hash"]
        assert verify_entries(entries).ok is True, "the forgery is consistent on its own terms"
        result = verify_entries(entries, key=KEY)
        assert result.ok is False
        assert result.problems[0].problem == "the entry is not signed with the key, although a key was given"

    def test_refuses_a_key_that_is_too_short_to_be_a_secret(self):
        with fails("invalid_request", "at least 16 bytes"):
            read_key("short")
        with pytest.raises(LeashError):
            read_key(bytes(8))
        with pytest.raises(LeashError):
            read_key(12345678901234567890)  # type: ignore[arg-type]
        with pytest.raises(LeashError):
            verify_entries([], key="short")
        assert read_key(None) is None
        assert len(read_key(bytes(16))) == 16
        # Text is counted in bytes, as it is in the TypeScript library.
        assert len(read_key("\xe9" * 8)) == 16


class TestACheckpointThatCannotBeOne:
    def test_is_refused_instead_of_quietly_never_being_met(self):
        log = make_log()
        entries = fill(log, 3)
        digest = entries[2]["hash"]
        bad = [
            {"seq": 0, "hash": digest},
            {"seq": -1, "hash": digest},
            {"seq": 1.5, "hash": digest},
            {"seq": 2**53, "hash": digest},
            {"seq": "3", "hash": digest},
            {"seq": True, "hash": digest},
            {"seq": 3},
            {"seq": 3, "hash": 7},
            "x",
            3,
            [],
            Checkpoint(0, digest),
            Checkpoint(3, None),
        ]
        for checkpoint in bad:
            for name in ("expect", "after"):
                with fails("invalid_request", r"^%s must be a checkpoint: a position \(seq\) and a hash$" % name):
                    verify_entries(entries, **{name: checkpoint})
                with fails("invalid_request", "must be a checkpoint"):
                    Verifier(**{name: checkpoint})
        with fails("invalid_request", "^expect must be a checkpoint"):
            log.verify(expect={"seq": 0, "hash": digest})

    def test_is_taken_in_every_form_a_real_one_comes_in(self):
        log = make_log()
        entries = fill(log, 3)
        digest = entries[2]["hash"]
        assert verify_entries(entries, expect=None, after=None).ok
        for checkpoint in ({"seq": 3, "hash": digest}, {"seq": 3.0, "hash": digest}, Checkpoint(3, digest), log.checkpoint()):
            assert verify_entries(entries, expect=checkpoint).ok
            assert log.verify(expect=checkpoint).ok
        assert verify_entries(entries[1:], after={"seq": 1.0, "hash": entries[0]["hash"]}).ok
