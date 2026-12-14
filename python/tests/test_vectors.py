"""The cases in spec/vectors, which this library and the TypeScript one must both answer the same."""

from __future__ import annotations

import struct

import pytest

from conftest import load, same
from leash_kit import canonical, limits, policy, record, util
from leash_kit.errors import LeashError


def outcome(work):
    try:
        return {"ok": work()}
    except LeashError as error:
        return {"error": {"code": error.code, "message": error.message}}


def expected(case):
    return {"error": case["error"]} if "error" in case else {"ok": case["ok"]}


# ------------------------------------------------------------- numbers


def test_numbers_are_written_as_rfc_8785_requires():
    cases = load("numbers.json")["cases"]
    assert len(cases) >= 1400
    for case in cases:
        value = struct.unpack(">d", bytes.fromhex(case["bits"]))[0]
        assert canonical.es_number(value) == case["text"], case["bits"]
        assert canonical.canonicalize(value) == case["text"], case["bits"]
        micros = canonical.to_micros(value)
        assert (None if micros is None else str(micros)) == case["micros"], case["bits"]


def test_whole_numbers_are_written_the_same_as_ints_and_as_floats():
    for case in load("numbers.json")["cases"]:
        value = struct.unpack(">d", bytes.fromhex(case["bits"]))[0]
        if value.is_integer() and abs(value) <= 2**53:
            assert canonical.canonicalize(int(value)) == case["text"]
            if value >= 0:
                assert str(canonical.to_micros(int(value))) == case["micros"]


def test_millionths_are_written_as_decimals():
    for case in load("numbers.json")["micros"]:
        assert canonical.format_micros(int(case["micros"])) == case["text"]


# ----------------------------------------------------------- canonical


def test_canonical_text_and_hash():
    for case in load("canonical.json")["cases"]:
        text = canonical.canonicalize(case["value"])
        assert text == case["text"], case["name"]
        assert canonical.sha256(text) == case["sha256"], case["name"]
        assert canonical.canonicalize(canonical.to_json(case["value"])) == case["text"], case["name"]


def test_hmac():
    for case in load("canonical.json")["hmac"]:
        assert canonical.hmac_sha256(case["key"].encode("utf-8"), case["text"]) == case["hmac"]


def test_text_is_repaired():
    for case in load("canonical.json")["repair"]:
        assert canonical.to_json(case["input"]) == case["output"]


def test_call_digests():
    for case in load("canonical.json")["digests"]:
        assert canonical.call_digest(case["action"], case["input"], case["args"]) == case["digest"]


# --------------------------------------------------------- time and names


def test_reading_times():
    for case in load("time.json")["read"]:
        same(outcome(lambda: util.read_time(case["input"], "expiresAt")), expected(case))


def test_periods():
    for case in load("time.json")["windows"]:
        assert util.window_key(case["per"], case["time"]) == case["key"]


def test_adding_seconds():
    for case in load("time.json")["add"]:
        assert util.add_seconds(case["time"], case["seconds"]) == case["output"], case


def test_store_keys():
    for case in load("names.json")["keys"]:
        who = case["principal"]
        agent, user, tenant = who["agentId"], who["userId"], who.get("tenantId")
        assert util.keys.grant(agent, user, tenant) == case["grant"]
        assert util.keys.grants_of_tenant(tenant or "") == case["grantsOfTenant"]
        assert util.keys.grants_of_agent(tenant or "", agent) == case["grantsOfAgent"]
        assert util.keys.grant_id("gr_0001") == case["grantId"]
        assert util.keys.usage("gr_0001") == case["usage"]
        assert util.keys.approval(tenant, "gr_0001", "f" * 64) == case["approval"]
        assert util.keys.approvals_of_grant(tenant, "gr_0001") == case["approvalsOfGrant"]
        assert util.keys.approvals_of_tenant(tenant or "") == case["approvalsOfTenant"]
        assert util.keys.approval_id("ap_0002") == case["approvalId"]


def test_ids():
    for case in load("names.json")["ids"]:
        same(outcome(lambda: util.check_id(case["value"], "id")), expected(case))


def test_action_names():
    for case in load("names.json")["actions"]:
        same(outcome(lambda: policy.check_action_name(case["value"])), expected(case))


def test_patterns():
    for case in load("names.json")["patterns"]:
        assert policy.pattern_matches(case["pattern"], case["action"]) is case["matches"]


# --------------------------------------------------------------- policy


def test_checking_rules():
    cases = load("policy.json")["rules"]
    assert len(cases) > 60
    for case in cases:
        same(outcome(lambda: policy.check_rules(case["input"], case.get("known"))), expected(case))


def test_checking_limits():
    for case in load("policy.json")["limits"]:
        given = None if case.get("absent") else case["input"]
        same(outcome(lambda: policy.check_limits(given, case.get("known"))), expected(case))


def test_what_rules_say_about_a_call():
    data = load("policy.json")["evaluate"]
    assert len(data["calls"]) > 40
    for call in data["calls"]:
        verdict = policy.evaluate_rules(data["rules"], call["action"], call["args"])
        same(verdict.to_dict(), call["verdict"])


# --------------------------------------------------------------- limits


def charge_dict(charge):
    return {
        "limit": charge.limit,
        "id": charge.id,
        "window": charge.window,
        "add": str(charge.add),
        "max": str(charge.max),
    }


def test_limit_names_and_words():
    for case in load("limits.json")["limits"]:
        assert limits.limit_id(case["limit"]) == case["id"]
        assert limits.describe_limit(case["limit"]) == case["description"]


def test_what_a_call_adds_to_each_limit():
    data = load("limits.json")
    stored = [case["limit"] for case in data["limits"]]
    for case in data["plans"]:
        plan = limits.plan_charges(stored, case["action"], case["args"], data["time"])
        if isinstance(plan, limits.Unmeasurable):
            same({"ok": False, "limit": plan.limit, "message": plan.message}, case["plan"])
        else:
            same({"ok": True, "charges": [charge_dict(charge) for charge in plan]}, case["plan"])


def test_how_the_totals_move():
    data = load("limits.json")
    stored = [case["limit"] for case in data["limits"]]
    live = {limits.limit_id(limit) for limit in stored}
    for step in data["flow"]:
        counters = limits.read_counters({"v": 1, "counters": step["before"]})
        plan = limits.plan_charges(stored, step["action"], step["args"], step["time"])
        assert isinstance(plan, list)
        exceeded = None
        if step["what"] == "subtract":
            counters = limits.subtract_charges(counters, plan)
        else:
            found = limits.first_exceeded(counters, plan)
            if found is None:
                counters = limits.add_charges(counters, plan, live)
            else:
                charge, used = found
                exceeded = {
                    "limit": charge.limit,
                    "used": str(used),
                    "message": limits.limit_message(stored[charge.limit - 1], charge, used),
                }
        same(exceeded, step["exceeded"])
        same(counters, step["after"])


def test_stored_totals_that_are_not_totals_are_refused():
    for bad in [
        {"counters": "garbage"},
        [],
        {"counters": {"short": {"window": "all", "used": "1"}}},
        {"counters": {"0123456789abcdef": {"window": "all", "used": "-1"}}},
        {"counters": {"0123456789abcdef": {"window": "all", "used": 1}}},
        {"counters": {"0123456789abcdef": {"window": "all", "used": "\u0661"}}},
        {"counters": {"0123456789abcdef\n": {"window": "all", "used": "1"}}},
    ]:
        with pytest.raises(LeashError) as raised:
            limits.read_counters(bad)
        assert raised.value.code == "store"
    assert limits.read_counters(None) == {}


# --------------------------------------------------------------- record


def test_checking_a_record():
    cases = load("record.json")["cases"]
    assert len(cases) > 30
    for case in cases:
        options = case.get("options", {})
        result = record.verify_entries(
            case["entries"], key=case.get("key"), expect=options.get("expect"), after=options.get("after")
        )
        same(result.to_dict(), case["result"])
