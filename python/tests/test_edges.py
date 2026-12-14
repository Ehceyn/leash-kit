"""The parts at the edge of the kit: reading who is calling, answering over HTTP, and the command line."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys

import pytest

import leash_kit
from leash_kit import Denied, HttpAnswer, Principal, http_answer_for, principal_from_claims
from leash_kit.canonical import canonicalize
from leash_kit.cli import USAGE, main

from helpers import WHO, allowed, bookkeeper, fails, pending, python, python_env, setup

KEY = "a secret that is long enough"


class TestReadingWhoIsCallingFromTokenClaims:
    def test_takes_the_person_from_sub_and_the_agent_from_the_client_the_token_was_issued_to(self):
        assert principal_from_claims({"sub": "user-1", "client_id": "agent-1"}) == Principal("agent-1", "user-1")
        assert principal_from_claims({"sub": "user-1", "azp": "agent-1"}) == Principal("agent-1", "user-1")
        assert principal_from_claims({"sub": "user-1", "client_id": "agent-1", "azp": "other"}) == Principal(
            "agent-1", "user-1"
        )
        assert principal_from_claims({"sub": "user-1", "client_id": "agent-1"}).tenant_id is None

    def test_prefers_the_actor_named_by_a_delegation_token(self):
        assert principal_from_claims({"sub": "user-1", "client_id": "gateway", "act": {"sub": "agent-7"}}) == Principal(
            "agent-7", "user-1"
        )
        # The outermost actor is the one acting now; actors nested inside it acted earlier.
        assert principal_from_claims({"sub": "user-1", "act": {"sub": "agent-7", "act": {"sub": "agent-1"}}}) == Principal(
            "agent-7", "user-1"
        )
        assert principal_from_claims({"sub": "user-1", "client_id": "agent-1", "act": "not an object"}) == Principal(
            "agent-1", "user-1"
        )
        assert principal_from_claims({"sub": "user-1", "client_id": "agent-1", "act": {"sub": ""}}) == Principal(
            "agent-1", "user-1"
        )

    def test_reads_the_customer_account_and_other_claims_the_product_names(self):
        assert principal_from_claims(
            {"sub": "user-1", "client_id": "agent-1", "org_id": "acme"}, tenant_claim="org_id"
        ) == Principal("agent-1", "user-1", "acme")
        assert principal_from_claims(
            {"uid": "user-1", "agent": "agent-1", "sub": "x", "client_id": "y"}, user_claim="uid", agent_claim="agent"
        ) == Principal("agent-1", "user-1")

    def test_refuses_to_guess_when_a_part_is_missing(self):
        with fails("identity", 'no "sub" claim naming the person'):
            principal_from_claims({"client_id": "agent-1"})
        with fails("identity", 'no "sub" claim'):
            principal_from_claims({"sub": "", "client_id": "agent-1"})
        with fails("identity", 'no "sub" claim'):
            principal_from_claims({"sub": 42, "client_id": "agent-1"})
        with fails("identity", "names no agent"):
            principal_from_claims({"sub": "user-1"})
        with fails("identity", 'no "agent" claim naming the agent'):
            principal_from_claims({"sub": "user-1", "client_id": "agent-1"}, agent_claim="agent")
        with fails("identity", 'no "org_id" claim'):
            principal_from_claims({"sub": "user-1", "client_id": "agent-1"}, tenant_claim="org_id")
        with fails("identity", "no token claims"):
            principal_from_claims(None)  # type: ignore[arg-type]
        with fails("identity", "no token claims"):
            principal_from_claims("sub=user-1")  # type: ignore[arg-type]

    def test_refuses_a_token_an_application_got_for_itself(self):
        with fails("identity", "acting for itself, not for a person"):
            principal_from_claims({"sub": "agent-1", "client_id": "agent-1"})

    def test_gives_a_principal_the_guard_takes(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        who = principal_from_claims({"sub": WHO.user_id, "client_id": WHO.agent_id})
        allowed(kit.leash.authorize(who, "invoices.read"))
        assert who.to_dict() == {"agentId": WHO.agent_id, "userId": WHO.user_id}
        assert Principal("a", "u", "t").to_dict() == {"agentId": "a", "userId": "u", "tenantId": "t"}


class TestAnsweringOverHttp:
    def test_answers_403_for_a_refusal(self):
        answer = http_answer_for(
            Denied(
                action="payments.create",
                code="limit_exceeded",
                message="Limit 1 of the grant is reached.",
                grant_id="gr_1",
                limit=1,
            )
        )
        assert answer == HttpAnswer(
            status=403,
            headers={"content-type": "application/json"},
            body={"error": "action_denied", "code": "limit_exceeded", "message": "Limit 1 of the grant is reached.", "limit": 1},
        )
        assert list(answer.body) == ["error", "code", "message", "limit"]

    def test_says_which_rule_refused(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        answer = http_answer_for(kit.leash.authorize(WHO, "payroll.run"))
        assert (answer.status, answer.body["code"], answer.body["rule"]) == (403, "rule_denied", 5)
        assert "limit" not in answer.body
        json.dumps(answer.body)

    def test_answers_202_for_a_call_that_waits_for_a_person(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        decision = pending(kit.leash.authorize(WHO, "payments.create", {"amount": 900}))
        answer = http_answer_for(decision, approval_url=lambda approval: "https://books.example/approvals/" + approval.id)
        assert answer == HttpAnswer(
            status=202,
            headers={"content-type": "application/json", "retry-after": "30"},
            body={
                "status": "pending_approval",
                "approvalId": decision.approval.id,
                "expiresAt": "2026-12-12T09:00:00.000Z",
                "message": decision.message,
                "approvalUrl": "https://books.example/approvals/" + decision.approval.id,
            },
        )
        assert "approvalUrl" not in http_answer_for(decision).body

    def test_has_no_answer_for_a_call_that_may_go_ahead(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        with pytest.raises(TypeError, match="refused or is waiting"):
            http_answer_for(kit.leash.authorize(WHO, "invoices.read"))  # type: ignore[arg-type]


def run(args, env=None):
    out: list[str] = []
    err: list[str] = []
    code = main(list(args), out.append, err.append, {} if env is None else env)
    return code, "".join(out), "".join(err)


def exported(**options):
    kit = setup(**options)
    grant = kit.leash.grants.create(**bookkeeper())
    kit.leash.run(WHO, "invoices.read", {"id": 1}, lambda: "ok")
    kit.leash.authorize(WHO, "payroll.run")
    kit.leash.grants.revoke(grant.id, by="user-ada")
    return "".join(kit.leash.record.export()), kit.leash.record.checkpoint()


def write(path, text):
    # Exactly these characters: no translation of line ends.
    with open(path, "w", encoding="utf-8", newline="") as file:
        file.write(text)
    return str(path)


class TestTheCommandLine:
    def test_says_a_record_is_intact_and_prints_a_checkpoint_to_keep(self, tmp_path):
        text, checkpoint = exported()
        file = write(tmp_path / "intact.jsonl", text)
        code, out, err = run(["verify", file])
        assert code == 0
        assert err == ""
        assert out == (
            "%s: 5 entries (no tenant), positions 1 to 5.\n" % file
            + "INTACT. Every entry matches its hash and follows the entry before it.\n"
            + "Checkpoint: 5:%s\n" % checkpoint.hash
            + "Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to\n"
            + "--expect later proves that nothing up to this point was changed or removed.\n"
        )
        assert run(["verify", file, "--expect", "5:%s" % checkpoint.hash])[0] == 0
        assert run(["--expect", "5:%s" % checkpoint.hash, "verify", file])[0] == 2, "the command comes first"

    def test_reads_a_file_that_came_through_windows_tools(self, tmp_path):
        text, _ = exported()
        file = write(tmp_path / "windows.jsonl", "\ufeff" + text.replace("\n", "\r\n") + "\r\n")
        assert run(["verify", file])[0] == 0

    def test_reads_a_file_written_the_way_python_writes_text_by_default(self, tmp_path):
        text, _ = exported()
        path = tmp_path / "default.jsonl"
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)
        assert run(["verify", str(path)])[0] == 0

    def test_keeps_an_entry_on_one_line_whatever_characters_its_text_holds(self, tmp_path):
        # U+2028, U+2029 and U+0085 are line breaks to many tools. Inside an entry they are ordinary characters.
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        kit.leash.run(
            WHO, "invoices.read", {"text": "one\u2028two\u2029three\u0085four\u000bfive\u000csix\u001cseven"}, lambda: "ok"
        )
        text = "".join(kit.leash.record.export())
        assert len(text.split("\n")) == 4, "three entries, three lines"
        file = write(tmp_path / "separators.jsonl", text)
        code, out, _ = run(["verify", file])
        assert re.search(r"3 entries \(no tenant\), positions 1 to 3\.\nINTACT\.", out)
        assert code == 0
        # A file far larger than one read from the disk, so that entries span reads.
        big = setup()
        big.leash.grants.create(**bookkeeper(limits=[]))
        for n in range(40):
            big.leash.run(WHO, "invoices.read", {"n": n, "text": "\u20ac\u2028\U0001f600" * 1500}, lambda: "ok")
        big_file = write(tmp_path / "big.jsonl", "".join(big.leash.record.export()))
        code, out, _ = run(["verify", big_file])
        assert re.search(r"81 entries \(no tenant\), positions 1 to 81\.\nINTACT\.", out)
        assert code == 0

    def test_skips_empty_lines_and_nothing_else(self, tmp_path):
        text, _ = exported()
        file = write(tmp_path / "gaps.jsonl", "\n \t\r\n" + text.replace("\n", "\n\n") + "   \n")
        assert run(["verify", file])[0] == 0
        write(tmp_path / "gaps.jsonl", text + "\xa0\n")
        code, out, _ = run(["verify", file])
        assert code == 1
        assert "1 line is not JSON." in out

    def test_says_where_a_record_was_changed(self, tmp_path):
        text, _ = exported()
        file = write(tmp_path / "changed.jsonl", text.replace('"payroll.run"', '"payroll.view"'))
        code, out, _ = run(["verify", file])
        assert code == 1
        assert "NOT INTACT.\n  entry 4: the hash does not match the content: the entry was changed\n" in out

    def test_notices_entries_removed_from_the_end_given_a_checkpoint(self, tmp_path):
        text, checkpoint = exported()
        file = write(tmp_path / "cut.jsonl", "\n".join(text.split("\n")[:3]) + "\n")
        assert run(["verify", file])[0] == 0, "without a checkpoint a shortened record looks whole"
        code, out, _ = run(["verify", file, "--expect", "5:%s" % checkpoint.hash])
        assert code == 1
        assert "the record ends at position 3, before the checkpoint at 5: entries were removed from the end" in out

    def test_notices_lines_that_are_not_entries(self, tmp_path):
        text, _ = exported()
        file = write(tmp_path / "junk.jsonl", text + "not json\n")
        code, out, _ = run(["verify", file])
        assert code == 1
        assert "1 line is not JSON." in out
        for junk in ["NaN", "Infinity", "-Infinity", "{'seq': 6}", "[1,]", '{"seq":6,}', '"\ttab"', "\ufeff{}"]:
            write(tmp_path / "junk.jsonl", text + junk + "\n" + junk + "\n")
            code, out, _ = run(["verify", file])
            assert (code, "2 lines are not JSON." in out) == (1, True), junk
        # Things that are JSON, and are not entries.
        for other in ["5", "null", "[]", '"text"', "{}", "1e999", '{"seq":' + "9" * 5000 + "}", "[" * 100000]:
            write(tmp_path / "junk.jsonl", text + other + "\n")
            code, out, err = run(["verify", file])
            assert (code, err) == (1, ""), other[:20]

    def test_reads_bytes_that_are_not_text_as_a_changed_record_not_as_a_crash(self, tmp_path):
        text, _ = exported()
        path = tmp_path / "bytes.jsonl"
        path.write_bytes(text.encode("utf-8").replace(b"invoices.read", b"invoices.\xff\xfe"))
        code, out, err = run(["verify", str(path)])
        assert (code, err) == (1, "")
        assert "the hash does not match the content" in out

    def test_checks_a_signed_record_with_its_key_and_says_so_when_the_key_is_missing_or_wrong(self, tmp_path):
        text, _ = exported(record_key=KEY)
        file = write(tmp_path / "signed.jsonl", text)
        assert run(["verify", file, "--key-env", "RECORD_KEY"], {"RECORD_KEY": KEY})[0] == 0
        as_hex = KEY.encode("utf-8").hex()
        assert run(["verify", file, "--key-hex-env", "RECORD_KEY_HEX"], {"RECORD_KEY_HEX": as_hex})[0] == 0
        assert run(["verify", file, "--key-hex-env", "RECORD_KEY_HEX"], {"RECORD_KEY_HEX": as_hex.upper()})[0] == 0

        code, out, _ = run(["verify", file, "--key-env", "RECORD_KEY"], {"RECORD_KEY": "another secret, just as long"})
        assert code == 1
        assert "entry 1: the hash does not match the content" in out
        code, out, _ = run(["verify", file])
        assert code == 1
        assert "signed with a key, and no key was given to check it with" in out
        code, _, err = run(["verify", file, "--key-env", "RECORD_KEY"], {"RECORD_KEY": "short"})
        assert code == 2
        assert "the record key must be at least 16 bytes long" in err

    def test_prints_the_result_as_json_when_asked(self, tmp_path):
        text, checkpoint = exported()
        file = write(tmp_path / "json.jsonl", text)
        code, out, _ = run(["verify", file, "--json"])
        assert code == 0
        assert json.loads(out) == {
            "ok": True,
            "chain": "",
            "checked": 5,
            "firstSeq": 1,
            "problems": [],
            "head": checkpoint.to_dict(),
        }
        assert out == (
            '{\n  "ok": true,\n  "chain": "",\n  "checked": 5,\n  "firstSeq": 1,\n  "problems": [],\n'
            '  "head": {\n    "seq": 5,\n    "hash": "%s"\n  }\n}\n' % checkpoint.hash
        )
        write(tmp_path / "json.jsonl", text.replace('"payroll.run"', '"payroll.view"'))
        code, out, _ = run(["verify", "--json", file])
        assert code == 1
        assert json.loads(out)["problems"] == [
            {"seq": 4, "problem": "the hash does not match the content: the entry was changed"}
        ]

    def test_names_the_tenant_whose_record_it_is(self, tmp_path):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(tenant_id="acme"))
        file = write(tmp_path / "acme.jsonl", "".join(kit.leash.record.export("acme")))
        code, out, _ = run(["verify", file])
        assert code == 0
        assert out.startswith('%s: 1 entry (tenant "acme"), positions 1 to 1.\n' % file)

    def test_treats_an_empty_file_as_an_empty_record(self, tmp_path):
        file = write(tmp_path / "empty.jsonl", "")
        code, out, _ = run(["verify", file])
        assert code == 0
        assert out == "%s: no entries.\nINTACT. Every entry matches its hash and follows the entry before it.\n" % file
        code, out, _ = run(["verify", file, "--expect", "1:" + "a" * 64])
        assert code == 1
        assert "the record ends at position 0, before the checkpoint at 1" in out

    def test_answers_2_when_it_could_not_run_the_check(self, tmp_path):
        code, out, err = run(["verify", str(tmp_path / "nope.jsonl")])
        assert (code, out) == (2, "")
        assert re.match(r"leash-kit: .*nope\.jsonl", err)
        assert run(["verify", str(tmp_path)])[0] == 2, "a folder is not a record"
        for args in [
            [],
            ["check", "x"],
            ["verify"],
            ["verify", "a", "b"],
            ["verify", "a", "--expect"],
            ["verify", "a", "--expect", "5:abc"],
            ["verify", "a", "--expect", "5:" + "A" * 64],
            ["verify", "a", "--expect", "\u0665:" + "a" * 64],
            ["verify", "a", "--wat"],
            ["verify", "a", "--key-env"],
        ]:
            assert run(args)[0] == 2, " ".join(args)
        assert "the environment variable NOPE is not set" in run(["verify", "a", "--key-env", "NOPE"])[2]
        assert "the environment variable K is not set" in run(["verify", "a", "--key-env", "K"], {"K": ""})[2]
        assert "does not hold hex digits" in run(["verify", "a", "--key-hex-env", "K"], {"K": "xyz"})[2]
        assert "does not hold hex digits" in run(["verify", "a", "--key-hex-env", "K"], {"K": "abc"})[2]
        code, out, err = run(["verify", "a", "--wat"])
        assert err == "leash-kit: unknown option --wat\n\n" + USAGE and out == ""
        code, out, err = run(["--help"])
        assert (code, err) == (0, "")
        assert out.startswith("Usage: leash-kit verify <file>")
        assert run(["verify", "-h"])[0] == 0
        assert run([])[1] == USAGE

    def test_runs_as_a_command_and_writes_utf8_with_plain_line_ends_on_every_system(self, tmp_path):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(tenant_id="caf\xe9 \u20ac"))
        file = write(tmp_path / "tenant.jsonl", "".join(kit.leash.record.export("caf\xe9 \u20ac")))
        result = python("-m", "leash_kit", "verify", file)
        assert result.returncode == 0, result.stderr
        assert b"\r" not in result.stdout
        assert result.stdout.decode("utf-8").startswith('%s: 1 entry (tenant "caf\xe9 \u20ac"), positions 1 to 1.\n' % file)

        changed = write(tmp_path / "changed.jsonl", "".join(kit.leash.record.export("caf\xe9 \u20ac")).replace("gr_", "gx_"))
        result = python("-m", "leash_kit", "verify", changed, "--json")
        assert result.returncode == 1
        assert json.loads(result.stdout.decode("utf-8"))["chain"] == "caf\xe9 \u20ac"

        result = python("-m", "leash_kit", "verify", str(tmp_path / "nope.jsonl"))
        assert (result.returncode, result.stdout) == (2, b"")
        assert result.stderr.startswith(b"leash-kit: ")
        assert python("-m", "leash_kit").returncode == 2
        assert python("-m", "leash_kit", "--help").stdout.decode("utf-8") == USAGE

    def test_reads_the_key_from_the_real_environment(self, tmp_path):
        text, _ = exported(record_key=KEY)
        file = write(tmp_path / "signed.jsonl", text)
        result = python("-m", "leash_kit", "verify", file, "--key-env", "LEASH_TEST_KEY", env={"LEASH_TEST_KEY": KEY})
        assert result.returncode == 0, result.stderr
        assert python("-m", "leash_kit", "verify", file, "--key-env", "LEASH_TEST_KEY").returncode == 2

    def test_escapes_in_json_what_cannot_be_written_as_text(self, tmp_path):
        # An entry whose "chain" holds half a surrogate pair cannot be right, and must still be reported.
        line = '{"v":1,"chain":"half \\ud800 pair","seq":1,"prev":"%s","alg":"sha256","hash":"%s"}\n' % ("0" * 64, "f" * 64)
        file = write(tmp_path / "half.jsonl", line)
        code, out, err = run(["verify", file, "--json"])
        assert (code, err) == (1, "")
        assert '"chain": "half \\ud800 pair"' in out
        out.encode("utf-8")
        code, out, err = run(["verify", file])
        assert (code, err) == (1, "")
        out.encode("utf-8")
        result = python("-m", "leash_kit", "verify", file)
        assert result.returncode == 1 and result.stderr == b""


class TestThePackage:
    def test_exports_what_the_documentation_names(self):
        for name in [
            "Leash",
            "LeashError",
            "MemoryStore",
            "SqliteStore",
            "Principal",
            "GENESIS",
            "KEEP",
            "Verifier",
            "verify_entries",
            "principal_from_claims",
            "http_answer_for",
            "check_rules",
            "check_limits",
            "evaluate_rules",
            "describe_limit",
            "call_digest",
            "canonicalize",
            "to_json",
        ]:
            assert hasattr(leash_kit, name), "%s is exported" % name
        for name in leash_kit.__all__:
            assert getattr(leash_kit, name, None) is not None, "%s is listed and missing" % name
        assert sorted(leash_kit.__all__) == sorted(set(leash_kit.__all__))

    def test_carries_the_version_the_package_is_published_under(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(leash_kit.__file__))))
        project = os.path.join(root, "pyproject.toml")
        if not os.path.exists(project):
            pytest.skip("not running from the source tree")
        with open(project, encoding="utf-8") as file:
            found = re.search(r'^version = "([^"]+)"$', file.read(), re.MULTILINE)
        assert found is not None and found.group(1) == leash_kit.__version__

    def test_says_it_is_typed_and_is_written_for_python_3_10(self):
        folder = os.path.dirname(os.path.abspath(leash_kit.__file__))
        assert os.path.exists(os.path.join(folder, "py.typed"))
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(folder, name), "rb") as file:
                source = file.read()
            assert all(byte < 128 for byte in source), "%s holds characters outside ASCII" % name
            assert b"\r" not in source, "%s has Windows line ends" % name
            ast.parse(source.decode("ascii"), filename=name, feature_version=(3, 10))

    def test_imports_nothing_but_the_standard_library(self):
        code = (
            "import sys\n"
            "before = set(sys.modules)\n"
            "import leash_kit, leash_kit.cli, leash_kit.http, leash_kit.identity, leash_kit.testing, leash_kit.sqlite\n"
            "names = sorted({name.split('.')[0] for name in set(sys.modules) - before})\n"
            "outside = [name for name in names if name != 'leash_kit' and name not in sys.stdlib_module_names\n"
            "           and not name.startswith('_')]\n"
            "assert outside == [], outside\n"
            "print('fine')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=120, env=python_env())
        assert (result.returncode, result.stdout.strip()) == (0, b"fine"), result.stderr.decode("utf-8", "replace")


class TestTheCommandLineAndLargeNumbers:
    def test_takes_only_a_real_position_as_a_checkpoint(self, tmp_path):
        zeros = "0" * 64
        for position in ("0", "000", "9007199254740992", "9" * 40, "9" * 5000):
            code, out, err = run(["verify", "a", "--expect", "%s:%s" % (position, zeros)])
            assert code == 2, position[:20]
            assert "--expect must look like 152:<64 hex digits>" in err
        text, checkpoint = exported()
        file = write(tmp_path / "record.jsonl", text)
        assert run(["verify", file, "--expect", "000%d:%s" % (checkpoint.seq, checkpoint.hash)])[0] == 0
        # The largest position there is: a real checkpoint, of a record far longer than this one.
        code, out, err = run(["verify", file, "--expect", "9007199254740991:%s" % checkpoint.hash])
        assert code == 1
        assert "the record ends at position 5, before the checkpoint at 9007199254740991" in out

    def test_reads_a_line_as_json_however_many_digits_a_number_in_it_has(self, tmp_path):
        text, _ = exported()
        lines = text.splitlines()
        entry = json.loads(lines[1])
        entry["input"] = {"n": 0}
        for digits, found in (("9" * 400, "cannot be hashed"), ("9" * 5000, "cannot be hashed"), ("-" + "9" * 5000, "cannot be hashed"), ("9" * 30, "the entry was changed")):
            lines[1] = canonicalize(entry).replace('"n":0', '"n":' + digits)
            file = write(tmp_path / "digits.jsonl", "\n".join(lines) + "\n")
            code, out, err = run(["verify", file])
            assert (code, err) == (1, ""), digits[:20]
            assert "is not JSON" not in out and "are not JSON" not in out, "the line is JSON, whatever is wrong with the entry"
            assert ("entry 2: " in out) and (found in out), out
        # A position with that many digits is no position.
        entry["seq"] = 0
        lines[1] = canonicalize(entry).replace('"seq":0', '"seq":' + "9" * 5000)
        file = write(tmp_path / "position.jsonl", "\n".join(lines) + "\n")
        code, out, err = run(["verify", file])
        assert code == 1 and 'the entry has no valid position ("seq")' in out and "not JSON" not in out
