"""The TypeScript library and the Python library, taking turns on the same data.

One writes a database and an exported record; the other reads them, checks
them and carries on; then the first looks again. The database is a SQLite
file, and then a PostgreSQL server. Both command lines are run over the same
files and must print the same bytes.

These tests need Node and the built TypeScript library (``npm run build`` in
``typescript/``). Without them they are skipped, unless the environment
variable ``LEASH_KIT_REQUIRE_NODE`` is set: then their absence is an error.
The ones on PostgreSQL also need a server (see postgres_server.py) and the
packages that ``npm ci`` installs in ``typescript/``.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from leash_kit import Leash, PostgresStore, Principal, SqliteStore, call_digest

import postgres_server
from conftest import ROOT, same
from helpers import python, python_env

DIST = ROOT / "typescript" / "dist"
NODE_SIDE = pathlib.Path(__file__).with_name("node_side.mjs")
KEY = "a secret shared by both sides"


def _node_is_usable() -> bool:
    node = shutil.which("node")
    if node is None or not (DIST / "index.js").exists() or not (DIST / "bin.js").exists():
        return False
    try:
        version = subprocess.run([node, "--version"], capture_output=True, timeout=60).stdout.decode().strip()
        major, minor = (int(part) for part in version.lstrip("v").split(".")[:2])
    except (OSError, ValueError):
        return False
    return (major, minor) >= (22, 13)


if os.environ.get("LEASH_KIT_REQUIRE_NODE") and not _node_is_usable():
    # Where these tests must run (the project's own CI), a silent skip would hide that they did not.
    raise RuntimeError("LEASH_KIT_REQUIRE_NODE is set, and Node 22.13 or later with typescript/dist was not found")

pytestmark = pytest.mark.skipif(not _node_is_usable(), reason="needs Node 22.13 or later and typescript/dist")


@pytest.fixture(params=["sqlite", "postgres"])
def databases(request, tmp_path):
    """Gives a fresh database for a name: a SQLite file, or a schema of its own on a PostgreSQL server."""
    if request.param == "sqlite":
        return lambda name: str(tmp_path / (name + ".db"))
    if postgres_server.URL is None:
        pytest.skip("set LEASH_KIT_POSTGRES_URL to run this")
    if not (ROOT / "typescript" / "node_modules" / "pg").is_dir():
        if os.environ.get("LEASH_KIT_REQUIRE_NODE") and os.environ.get("LEASH_KIT_REQUIRE_POSTGRES"):
            raise RuntimeError("the pg package is not in typescript/node_modules: run npm ci there")
        pytest.skip("needs the pg package in typescript/node_modules")
    server = request.getfixturevalue("postgres")
    made: dict[str, str] = {}

    def database(name: str) -> str:
        if name not in made:
            made[name] = server.address(server.schema())
        return made[name]

    return database


def open_store(database: str):
    """The store on a database, and what closes it. As in node_side.mjs."""
    if database.startswith(("postgres://", "postgresql://")):
        from psycopg_pool import ConnectionPool

        pool = ConnectionPool(database, min_size=1, max_size=4, kwargs={"autocommit": True}, open=True)
        store = PostgresStore(pool)
        store.setup()
        return store, pool.close
    store = SqliteStore(database)
    return store, store.close

AWKWARD = "Zo\xeb \u20ac\u2028 \U0001f511 \"quoted\" \\ tab\t"

GRANT = {
    "agentId": "agent-books",
    "userId": "user-ada",
    "tenantId": "acme/\xfcber",
    "label": "Boekhouder " + AWKWARD,
    "rules": [
        {"action": ["invoices.read", "transactions.categorise"], "effect": "allow"},
        {"action": "payments.create", "effect": "allow"},
        {
            "action": "payments.create",
            "effect": "approve",
            "when": [{"arg": "amount", "op": "gt", "value": 500}],
            "note": "Payments above 500 need a person.",
        },
        {"action": "payroll.*", "effect": "deny"},
    ],
    "limits": [
        {"max": 6, "per": "grant"},
        {"action": "payments.create", "max": 2000.5, "per": "grant", "sum": "amount"},
    ],
}

LARGE = {
    "amount": 900,
    "to": AWKWARD,
    "memo": {"nested": [1.5, 1e21, -0.0, True, None, 1e-7], "id": 9007199254740991, "": "empty key"},
}

FIRST = [
    {"action": "invoices.read", "input": {"id": "INV-1", "text": AWKWARD}},
    {"action": "payments.create", "input": {"amount": 199.99, "to": AWKWARD}},
    {"action": "payments.create", "input": LARGE},
    {"action": "payroll.run", "input": {}},
    {"action": "invoices.read", "input": None},
    {"action": "payments.create", "input": {"amount": "a lot", "to": "Acme Ltd"}},
]

SECOND = [
    {"action": "payments.create", "input": LARGE},
    # 199.99 + 900 + 900.51 is exactly the maximum of 2000.5: there is room, so a person is asked.
    {"action": "payments.create", "input": {"amount": 900.51, "to": "Acme Ltd"}},
    {"action": "payments.create", "input": {"amount": 900.52, "to": "Acme Ltd"}},
    {"action": "payments.create", "input": {"amount": 0.02, "to": "Acme Ltd"}},
    {"action": "invoices.read", "input": {"id": "INV-2"}},
    {"action": "invoices.read", "input": {"id": "INV-3"}},
]


def write_data(folder, **extra) -> str:
    data = {"key": KEY, "by": "admin-grace", "note": "Fine. " + AWKWARD, "grant": GRANT, "first": FIRST, "second": SECOND}
    data.update(extra)
    path = folder / ("data-%d.json" % len(list(folder.glob("data-*.json"))))
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def node_side(command: str, db_file: str, data_file: str, export_file: str):
    result = subprocess.run(
        ["node", "--no-warnings", str(NODE_SIDE), str(DIST), command, db_file, data_file, export_file],
        capture_output=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return json.loads(result.stdout.decode("utf-8"))


def python_side(command: str, db_file: str, data_file: str, export_file: str):
    """What node_side.mjs does, with the Python library."""
    with open(data_file, encoding="utf-8") as file:
        data = json.load(file)
    grant_data = data["grant"]
    tenant_id = grant_data["tenantId"]
    who = Principal(grant_data["agentId"], grant_data["userId"], tenant_id)
    store, close = open_store(db_file)
    leash = Leash(store, record_key=data["key"])

    def calls(items):
        results = []
        for call in items:
            decision = leash.authorize(who, call["action"], call["input"])
            if decision.status == "allowed":
                decision.complete()
            approval = getattr(decision, "approval_id", None)
            if decision.status == "pending":
                approval = decision.approval.id
            results.append({"status": decision.status, "code": getattr(decision, "code", None), "approval": approval})
        return results

    def state(results):
        (grant,) = leash.grants.list(tenant_id=tenant_id)
        with open(export_file, "w", encoding="utf-8", newline="") as file:
            file.writelines(leash.record.export(tenant_id))
        return {
            "results": results,
            "grant": grant.to_dict(),
            "usage": [usage.to_dict() for usage in leash.grants.usage(grant.id)],
            "approvals": [approval.to_dict() for approval in leash.approvals.list(tenant_id=tenant_id)],
            "checkpoint": leash.record.checkpoint(tenant_id).to_dict(),
            "verify": leash.record.verify(tenant_id, expect=data.get("expect")).to_dict(),
            "digests": [
                call_digest(call["action"], call["input"] or {}, call["input"] or {})
                for call in data["first"] + data["second"]
            ],
        }

    try:
        if command == "start":
            leash.grants.create(
                agent_id=grant_data["agentId"],
                user_id=grant_data["userId"],
                tenant_id=tenant_id,
                label=grant_data["label"],
                rules=grant_data["rules"],
                limits=grant_data["limits"],
                by=data["by"],
            )
            return state(calls(data["first"]))
        if command == "continue":
            (request,) = leash.approvals.list(tenant_id=tenant_id, status="pending")
            leash.approvals.approve(request.id, by=grant_data["userId"], note=data["note"])
            return state(calls(data["second"]))
        assert command == "look"
        return state([])
    finally:
        close()


SIDES = {"node": node_side, "python": python_side}


def outcomes(results):
    return [(result["status"], result["code"]) for result in results]


@pytest.mark.parametrize("first, second", [("node", "python"), ("python", "node")])
def test_one_side_carries_on_where_the_other_stopped(tmp_path, databases, first, second):
    db_file = databases("shared")
    data_file = write_data(tmp_path)

    def export(name: str) -> str:
        return str(tmp_path / (name + ".jsonl"))

    def text(name: str) -> bytes:
        return (tmp_path / (name + ".jsonl")).read_bytes()

    # 1. One side sets up a grant and takes the first calls.
    started = SIDES[first]("start", db_file, data_file, export("started"))
    assert outcomes(started["results"]) == [
        ("allowed", None),
        ("allowed", None),
        ("pending", None),
        ("denied", "rule_denied"),
        ("allowed", None),
        ("denied", "invalid_input"),
    ]
    assert started["verify"]["ok"] is True

    # 2. The other side reads the same database, and finds exactly the same things in it.
    seen = SIDES[second]("look", db_file, data_file, export("seen"))
    for part in ("grant", "usage", "approvals", "checkpoint", "verify", "digests"):
        same(seen[part], started[part])
    assert text("seen") == text("started"), "both sides export the record as the same bytes"
    assert [usage["used"] for usage in seen["usage"]] == [3, 199.99]
    assert len(set(started["digests"])) == len(FIRST) + len(SECOND) - 1, "the same call twice has one fingerprint"

    # 3. The other side has a person approve the waiting call, and carries on, holding to the first side's checkpoint.
    data_file = write_data(tmp_path, expect=started["checkpoint"])
    continued = SIDES[second]("continue", db_file, data_file, export("continued"))
    pending_id = started["results"][2]["approval"]
    assert outcomes(continued["results"]) == [
        ("allowed", None),
        ("pending", None),
        ("denied", "limit_exceeded"),
        ("allowed", None),
        ("allowed", None),
        ("denied", "limit_exceeded"),
    ]
    assert continued["results"][0]["approval"] == pending_id, "the approval asked for on one side is used on the other"
    assert continued["verify"]["ok"] is True
    assert [usage["used"] for usage in continued["usage"]] == [6, 1100.01]
    assert [usage["remaining"] for usage in continued["usage"]] == [0, 900.49]
    by_id = {approval["id"]: approval for approval in continued["approvals"]}
    assert by_id[pending_id]["status"] == "used"
    assert by_id[pending_id]["note"] == "Fine. " + AWKWARD
    assert sorted(approval["status"] for approval in continued["approvals"]) == ["pending", "used"]

    # 4. The first side looks again: the record the two wrote together is one intact chain.
    after = SIDES[first]("look", db_file, data_file, export("after"))
    for part in ("grant", "usage", "approvals", "checkpoint", "verify", "digests"):
        same(after[part], continued[part])
    assert text("after") == text("continued")
    assert after["verify"]["ok"] is True and after["verify"]["checked"] == continued["checkpoint"]["seq"]
    assert text("after").startswith(text("started")), "what was on record before is still there, unchanged"


def test_both_sides_decide_the_same_way_from_the_same_start(tmp_path, databases):
    results = {}
    for side in ("node", "python"):
        db_file = databases(side)
        started = SIDES[side]("start", db_file, write_data(tmp_path), str(tmp_path / (side + "-1.jsonl")))
        continued = SIDES[side]("continue", db_file, write_data(tmp_path), str(tmp_path / (side + "-2.jsonl")))
        results[side] = {
            "outcomes": outcomes(started["results"]) + outcomes(continued["results"]),
            "usage": continued["usage"],
            "digests": continued["digests"],
            "statuses": sorted(approval["status"] for approval in continued["approvals"]),
            "types": [
                json.loads(line)["type"]
                for line in (tmp_path / (side + "-2.jsonl")).read_text(encoding="utf-8").split("\n")
                if line
            ],
        }
    same(results["node"], results["python"])


def node_cli(*arguments: str, env=None):
    settings = dict(os.environ)
    settings.update(env or {})
    return subprocess.run(
        ["node", "--no-warnings", str(DIST / "bin.js"), *arguments], capture_output=True, timeout=120, env=settings
    )


def test_both_command_lines_say_the_same_about_the_same_files(tmp_path):
    db_file = str(tmp_path / "shared.db")
    data_file = write_data(tmp_path)
    started = python_side("start", db_file, data_file, str(tmp_path / "record.jsonl"))
    node_side("continue", db_file, data_file, str(tmp_path / "record.jsonl"))
    record = (tmp_path / "record.jsonl").read_text(encoding="utf-8")
    lines = record.split("\n")[:-1]
    checkpoint = "%d:%s" % (started["checkpoint"]["seq"], started["checkpoint"]["hash"])

    def write(name: str, text: str) -> str:
        path = tmp_path / name
        with open(path, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        return str(path)

    plain = Leash(SqliteStore(":memory:"))
    plain.grants.create(agent_id="a", user_id="u", rules=[{"action": "*", "effect": "allow"}])
    plain.authorize(Principal("a", "u"), "x.y", {"text": AWKWARD})
    unsigned = "".join(plain.record.export())

    key = {"RECORD_KEY": KEY, "RECORD_KEY_HEX": KEY.encode("utf-8").hex(), "WRONG_KEY": "another secret, just as long"}
    half = '{"v":1,"chain":"half \\ud800 pair","seq":1,"prev":"%s","alg":"sha256","hash":"%s"}\n' % ("0" * 64, "f" * 64)
    cases = [
        (["verify", str(tmp_path / "record.jsonl"), "--key-env", "RECORD_KEY"], 0),
        (["verify", str(tmp_path / "record.jsonl"), "--key-hex-env", "RECORD_KEY_HEX", "--json"], 0),
        (["verify", str(tmp_path / "record.jsonl"), "--key-env", "RECORD_KEY", "--expect", checkpoint], 0),
        (["verify", str(tmp_path / "record.jsonl")], 1),
        (["verify", str(tmp_path / "record.jsonl"), "--json"], 1),
        (["verify", str(tmp_path / "record.jsonl"), "--key-env", "WRONG_KEY"], 1),
        (["verify", write("unsigned.jsonl", unsigned)], 0),
        (["verify", write("unsigned.jsonl", unsigned), "--json"], 0),
        (["verify", write("unsigned.jsonl", unsigned), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("windows.jsonl", "\ufeff" + record.replace("\n", "\r\n")), "--key-env", "RECORD_KEY"], 0),
        (["verify", write("gaps.jsonl", "\n \t\n" + record.replace("\n", "\n\n")), "--key-env", "RECORD_KEY"], 0),
        (["verify", write("changed.jsonl", record.replace("INV-1", "INV-9")), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("changed.jsonl", record.replace("INV-1", "INV-9")), "--key-env", "RECORD_KEY", "--json"], 1),
        (["verify", write("cut.jsonl", "\n".join(lines[:4]) + "\n"), "--key-env", "RECORD_KEY"], 0),
        (["verify", write("cut.jsonl", "\n".join(lines[:4]) + "\n"), "--key-env", "RECORD_KEY", "--expect", checkpoint], 1),
        (["verify", write("slice.jsonl", "\n".join(lines[3:]) + "\n"), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("swapped.jsonl", "\n".join([lines[1], lines[0]] + lines[2:]) + "\n"), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("removed.jsonl", "\n".join(lines[:2] + lines[3:]) + "\n"), "--key-env", "RECORD_KEY", "--json"], 1),
        (["verify", write("all-wrong.jsonl", record.replace("agent-books", "agent-other")), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("junk.jsonl", record + "not json\n\xa0\n5\nnull\n[]\n{}\n"), "--key-env", "RECORD_KEY"], 1),
        (["verify", write("junk.jsonl", record + "not json\n\xa0\n5\nnull\n[]\n{}\n"), "--key-env", "RECORD_KEY", "--json"], 1),
        (["verify", write("numbers.jsonl", '{"seq":1.0,"v":1.0}\n{"seq":2.5}\n{"seq":true}\n{"seq":1e999}\n')], 1),
        (["verify", write("numbers.jsonl", '{"seq":1.0,"v":1.0}\n{"seq":2.5}\n{"seq":true}\n{"seq":1e999}\n'), "--json"], 1),
        (["verify", write("half.jsonl", half)], 1),
        (["verify", write("half.jsonl", half), "--json"], 1),
        (["verify", write("empty.jsonl", "")], 0),
        (["verify", write("empty.jsonl", ""), "--json"], 0),
        (["verify", write("empty.jsonl", ""), "--expect", "1:" + "a" * 64], 1),
        (["--help"], 0),
        ([], 2),
        (["verify"], 2),
        (["check", "x"], 2),
        (["verify", "a", "b"], 2),
        (["verify", "a", "--wat"], 2),
        (["verify", "a", "--expect", "5:abc"], 2),
        (["verify", "a", "--key-env", "NOT_SET_ANYWHERE"], 2),
        (["verify", "a", "--key-hex-env", "WRONG_KEY"], 2),
    ]
    for arguments, expected in cases:
        from_node = node_cli(*arguments, env=key)
        from_python = python("-m", "leash_kit", *arguments, env=key)
        told = " ".join(arguments[:1] + [os.path.basename(arguments[1])] + arguments[2:]) if len(arguments) > 1 else str(arguments)
        assert from_node.returncode == expected, (told, from_node.stdout.decode("utf-8", "replace"))
        assert from_python.returncode == expected, (told, from_python.stdout.decode("utf-8", "replace"))
        assert from_python.stdout == from_node.stdout, told
        assert from_python.stderr == from_node.stderr, told
        assert b"\r" not in from_python.stdout


def test_node_and_python_processes_share_one_database_and_hold_the_limit_together(tmp_path, databases):
    db_file = databases("busy")
    grant = dict(GRANT, rules=[{"action": "*", "effect": "allow"}], limits=[{"max": 20, "per": "grant"}])
    data_file = write_data(tmp_path, grant=grant, first=[], second=[], rounds=12)
    python_side("start", db_file, data_file, str(tmp_path / "start.jsonl"))

    work = (
        "import json, sys\n"
        "from leash_kit import Leash, PostgresStore, Principal, SqliteStore\n"
        "data = json.load(open(sys.argv[2], encoding='utf-8'))\n"
        "grant = data['grant']\n"
        "if sys.argv[1].startswith('postgres'):\n"
        "    from psycopg_pool import ConnectionPool\n"
        "    pool = ConnectionPool(sys.argv[1], kwargs={'autocommit': True}, open=True)\n"
        "    store, close = PostgresStore(pool), pool.close\n"
        "    store.setup()\n"
        "else:\n"
        "    store = SqliteStore(sys.argv[1])\n"
        "    close = store.close\n"
        "leash = Leash(store, record_key=data['key'])\n"
        "who = Principal(grant['agentId'], grant['userId'], grant['tenantId'])\n"
        "count = 0\n"
        "for n in range(data['rounds']):\n"
        "    decision = leash.authorize(who, 'invoices.read', {'n': n, 'by': 'python'})\n"
        "    if decision.status == 'allowed':\n"
        "        decision.complete()\n"
        "        count += 1\n"
        "close()\n"
        "print(json.dumps({'count': count}))\n"
    )
    workers = []
    for number in range(2):
        workers.append(
            subprocess.Popen(
                ["node", "--no-warnings", str(NODE_SIDE), str(DIST), "work", db_file, data_file, str(tmp_path / "unused")],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        )
        workers.append(
            subprocess.Popen(
                [sys.executable, "-c", work, db_file, data_file],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=python_env(),
            )
        )
    counts = []
    for worker in workers:
        out, err = worker.communicate(timeout=240)
        assert worker.returncode == 0, err.decode("utf-8", "replace")
        counts.append(json.loads(out.decode("utf-8"))["count"])
    assert sum(counts) == 20, counts

    for side in ("node", "python"):
        found = SIDES[side]("look", db_file, data_file, str(tmp_path / (side + ".jsonl")))
        assert found["verify"]["ok"] is True
        assert found["verify"]["checked"] == 1 + 48 + 20
        assert found["usage"][0]["used"] == 20
    assert (tmp_path / "node.jsonl").read_bytes() == (tmp_path / "python.jsonl").read_bytes()
