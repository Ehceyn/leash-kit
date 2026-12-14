"""Numbers that a JSON number does not hold exactly.

A JSON number holds every whole number up to 2^53 - 1 and only some beyond.
Python holds them all, and reads them all from a request. The kit takes a
number when the number JSON writes for it reads back as exactly that number.
Any other is refused: recorded, fingerprinted or judged, it would be some
other number than the one the caller holds.
"""

from __future__ import annotations

import decimal
import json
import sys

import pytest

from leash_kit import LeashError, call_digest, check_rules, evaluate_rules
from leash_kit._context import read_grant
from leash_kit.canonical import MAX_SAFE_INTEGER, NotJsonNumber, canonicalize, json_numbers, to_json
from leash_kit.util import keys

from helpers import AGENT, USER, WHO, allowed, bookkeeper, denied, fails, pending, setup

REFUSED = "a number beyond what a JSON number holds exactly must be given as text"
UNREADABLE = "The arguments of the call could not be read: %s." % REFUSED

KEPT = [
    (MAX_SAFE_INTEGER, MAX_SAFE_INTEGER),
    (-MAX_SAFE_INTEGER, -MAX_SAFE_INTEGER),
    (2**53, 9007199254740992.0),
    (2**53 + 2, 9007199254740994.0),
    (10**18, 1e18),
    (-(10**18), -1e18),
    # 2^60 is written 1152921504606847000, and that is the whole number which is taken.
    (1152921504606847000, float(2**60)),
    (123456789012345680000, 1.2345678901234568e20),
    (10**22, 1e22),
    (10**23, 1e23),
    (17976931348623157 * 10**292, sys.float_info.max),
]

NOT_KEPT = [
    2**53 + 1,
    -(2**53) - 1,
    10**18 + 1,
    2**60,
    -(2**60),
    2**64,
    123456789012345683968,
    int(sys.float_info.max),
    int(sys.float_info.max) + 1,
    10**400,
    10**5000,
]


def taken(value):
    """What ``to_json`` makes of a value, or the word "refused"."""
    try:
        return to_json(value)
    except NotJsonNumber:
        return "refused"


class TestWhatIsTaken:
    def test_takes_a_whole_number_that_json_writes_as_itself(self):
        for given, expected in KEPT:
            made = to_json(given)
            assert made == expected, given
            assert type(made) is type(expected), given
            assert decimal.Decimal(canonicalize(made)) == given, "what is written reads back as what was given"

    def test_refuses_any_other(self):
        for given in NOT_KEPT:
            with pytest.raises(NotJsonNumber) as raised:
                to_json({"id": [given]})
            assert str(raised.value) == REFUSED
            assert isinstance(raised.value, TypeError)

    def test_treats_a_decimal_as_it_treats_a_whole_number(self):
        assert to_json(decimal.Decimal("199.99")) == 199.99
        assert to_json(decimal.Decimal("199.990")) == 199.99
        assert to_json(decimal.Decimal("1e21")) == 1e21
        for text in ("0.1000000000000000055511151231257827", "1234567.89012345678901", "1e400", "-1e400"):
            with pytest.raises(NotJsonNumber):
                to_json(decimal.Decimal(text))
        # One number, two ways of holding it: one answer.
        for number in [given for given, _ in KEPT] + [given for given in NOT_KEPT if abs(given) < 10**400]:
            assert taken(decimal.Decimal(number)) == taken(number), number

    def test_never_gives_two_numbers_the_same_fingerprint(self):
        numbers = (
            [2**53 + n for n in range(-2, 6)]
            + [10**18 + n for n in range(-3, 4)]
            + [2**60, 1152921504606847000, decimal.Decimal(2**60), decimal.Decimal("1152921504606847000")]
            + [123456789012345680000, 123456789012345683968, 1.2345678901234568e20, 2**64, float(2**64)]
        )
        value_of = {}
        for number in numbers:
            try:
                digest = call_digest("pay", {"account": number}, {"account": number})
            except NotJsonNumber:
                continue
            # The number a JSON reader takes the written text for.
            value = decimal.Decimal(repr(number)) if isinstance(number, float) else decimal.Decimal(number)
            assert value_of.setdefault(digest, value) == value, number
        assert len(value_of) == 9

    def test_does_not_round_a_number_into_the_fingerprint_of_another_call(self):
        for account in (2**53 + 1, decimal.Decimal(2**53 + 1), 2**60):
            with pytest.raises(NotJsonNumber):
                call_digest("pay", {"account": account}, {})
            with pytest.raises(NotJsonNumber):
                call_digest("pay", {}, {"account": account})

    def test_reads_stored_numbers_as_json_holds_them(self):
        value = {"a": [1, 2.5, True, None, "x", {"b": MAX_SAFE_INTEGER}]}
        assert json_numbers(value) is value, "nothing to change, nothing copied"
        # 123456789012345680000 is how 1.2345678901234568e+20 is written: the shortest digits that read back as it.
        stored = {"rules": [{"value": 123456789012345680000}, {"value": [2**53 + 1, 7, True]}], "n": -(10**30)}
        read = json_numbers(stored)
        assert read == {"rules": [{"value": 1.2345678901234568e20}, {"value": [9007199254740992.0, 7, True]}], "n": -1e30}
        assert type(read["rules"][0]["value"]) is float
        assert read["rules"][1]["value"][2] is True
        assert stored["rules"][0]["value"] == 123456789012345680000, "what was handed in is left as it was"
        # A run of digits beyond any number is read as every JSON reader reads it.
        assert json_numbers({"n": [10**400, -(10**400)]}) == {"n": [float("inf"), float("-inf")]}

    def test_reads_a_decimal_inside_a_pydantic_model_as_pydantic_writes_it(self):
        pydantic = pytest.importorskip("pydantic")

        class Payment(pydantic.BaseModel):
            amount: decimal.Decimal
            count: int

        # pydantic writes a Decimal as text. As text, no rule can compare it: see the README.
        assert to_json({"payment": Payment(amount=decimal.Decimal("199.99"), count=3)}) == {
            "payment": {"amount": "199.99", "count": 3}
        }
        with pytest.raises(NotJsonNumber):
            to_json(Payment(amount=decimal.Decimal("1"), count=2**53 + 1))


class TestInRules:
    def test_takes_a_threshold_json_holds_and_refuses_one_it_does_not(self):
        rule = {"action": "payments.create", "effect": "deny", "when": [{"arg": "amount", "op": "gt", "value": 2**53}]}
        (checked,) = check_rules([rule])
        assert checked["when"][0]["value"] == 9007199254740992.0
        for op, operand in (
            ("gt", 2**53 + 1),
            ("eq", 2**53 + 1),
            ("ne", 10**400),
            ("in", [1, 2**53 + 1]),
            ("nin", [decimal.Decimal("0.1000000000000000055511151231257827")]),
        ):
            rule["when"][0].update(op=op, value=operand)
            with fails("invalid_grant", r"^rules: must not hold a number beyond what a JSON number holds exactly\. Give it as text$"):
                check_rules([rule])
        # The same digits given as text are text.
        rule["when"][0].update(op="eq", value=str(2**53 + 1))
        assert check_rules([rule])[0]["when"][0]["value"] == "9007199254740993"

    def test_judges_a_number_json_holds_and_refuses_a_call_with_one_it_does_not(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        # 2^53 is a number like any other: above 10,000, so refused by that rule.
        decided = denied(kit.leash.authorize(WHO, "payments.create", {"amount": 2**53}))
        assert decided.code == "rule_denied" and "could not be checked" not in decided.message
        assert kit.entries()[-1]["input"] == {"amount": 9007199254740992}
        # 2^53 + 1 is not a number JSON holds. The call is refused before any rule is asked.
        for amount in (2**53 + 1, decimal.Decimal(2**53 + 1), 10**400):
            refused = denied(kit.leash.authorize(WHO, "payments.create", {"amount": amount}))
            assert (refused.code, refused.message) == ("invalid_input", UNREADABLE)
            assert "input" not in kit.entries()[-1], "a number that could not be read is not written down as another"
        assert kit.errors == [], "this is the caller's mistake, not a problem inside the product"

    def test_refuses_it_wherever_it_is_in_the_call(self):
        kit = setup()
        kit.leash.define_action("lookup", args=lambda input, principal: {"account": 2**53 + 1})
        kit.leash.define_action("hidden", redact=lambda input: {"account": 2**53 + 1})
        kit.leash.grants.create(**bookkeeper(rules=[{"action": "*", "effect": "allow"}]))
        nested = {"lines": [{"ref": {"id": 2**53 + 1}}]}
        for action, given in (("invoices.read", nested), ("lookup", {}), ("hidden", {})):
            refused = denied(kit.leash.authorize(WHO, action, given))
            assert (refused.code, refused.message) == ("invalid_input", UNREADABLE), action
        assert kit.types() == ["grant.created"] + ["action.denied"] * 3

    def test_the_rules_alone_read_numbers_as_every_reader_of_json_does(self):
        rules = check_rules(
            [
                {"action": "pay", "effect": "allow"},
                {"action": "pay", "effect": "deny", "when": [{"arg": "amount", "op": "eq", "value": 9007199254740992}]},
            ]
        )
        # JSON text read by Python holds the exact whole number. Read by anything else, it holds 2^53.
        verdict = evaluate_rules(rules, "pay", json.loads('{"amount": 9007199254740993}'))
        assert (verdict.effect, verdict.rule) == ("deny", 2)
        assert evaluate_rules(rules, "pay", {"amount": 7}).effect == "allow"
        # A run of digits beyond any number is infinity to those readers, which no rule can compare.
        beyond = evaluate_rules(rules, "pay", {"amount": 10**400})
        assert (beyond.effect, beyond.rule, beyond.unclear) == ("deny", 2, "amount")

    def test_compares_a_stored_threshold_as_every_reader_of_the_store_does(self):
        kit = setup()
        kit.leash.grants.create(
            **bookkeeper(
                rules=[
                    {"action": "payments.create", "effect": "allow"},
                    {"action": "payments.create", "effect": "deny", "when": [{"arg": "amount", "op": "gt", "value": 5}]},
                ]
            )
        )
        # The grant as the TypeScript library stores a threshold of 1.2345678901234568e+20.
        key = keys.grant(AGENT, USER, None)
        item = kit.store.get(key)
        item.value["rules"][1]["when"][0]["value"] = 123456789012345680000
        assert kit.store.put(key, item.value, item.version)
        assert '"value":123456789012345680000' in canonicalize(kit.store.get(key).value)

        (grant,) = kit.leash.grants.list()
        assert grant.rules[1]["when"][0]["value"] == 1.2345678901234568e20
        # The threshold itself is not above the threshold, however it is spelled.
        for amount in (1.2345678901234568e20, 123456789012345680000):
            allowed(kit.leash.authorize(WHO, "payments.create", {"amount": amount})).release()
        # The next number JSON holds is.
        assert denied(kit.leash.authorize(WHO, "payments.create", {"amount": 1.234567890123457e20})).code == "rule_denied"
        # A whole number in between is not a number JSON holds: the call is refused.
        assert denied(kit.leash.authorize(WHO, "payments.create", {"amount": 123456789012345683969})).code == "invalid_input"

    def test_refuses_a_stored_grant_with_a_number_no_json_number_comes_near(self):
        grant = {
            "v": 1,
            "id": "gr_1",
            "agentId": AGENT,
            "userId": USER,
            "rules": [{"action": ["*"], "effect": "deny", "when": [{"arg": "n", "op": "gt", "value": 10**400}]}],
            "limits": [],
            "status": "active",
        }
        with pytest.raises(LeashError) as raised:
            read_grant(grant)
        assert raised.value.code == "store"
        grant["rules"][0]["when"][0]["value"] = 10**30
        assert read_grant(grant)["rules"][0]["when"][0]["value"] == 1e30


class TestInLimits:
    def test_adds_up_a_number_json_holds_and_refuses_a_call_with_one_it_does_not(self):
        kit = setup()
        kit.leash.grants.create(
            **bookkeeper(
                rules=[{"action": "payments.create", "effect": "allow"}],
                limits=[{"action": "payments.create", "max": 1000, "per": "day", "sum": "amount"}],
            )
        )
        assert denied(kit.leash.authorize(WHO, "payments.create", {"amount": 2**53 + 1})).code == "invalid_input"
        assert denied(kit.leash.authorize(WHO, "payments.create", {"amount": 2**53})).code == "limit_exceeded"


class TestInApprovals:
    def test_an_approval_is_for_one_call_and_not_for_a_number_that_looks_like_it(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(rules=[{"action": "payments.create", "effect": "approve"}]))
        # The account as text: that is a call the kit can read.
        asked = pending(kit.leash.authorize(WHO, "payments.create", {"account": "9007199254740993", "amount": 10}))
        kit.leash.approvals.approve(asked.approval.id, by=USER)
        # The same digits as a number are not that call, and not a call at all.
        for account in (2**53 + 1, decimal.Decimal(2**53 + 1)):
            refused = denied(kit.leash.authorize(WHO, "payments.create", {"account": account, "amount": 10}))
            assert (refused.code, refused.message) == ("invalid_input", UNREADABLE)
        # The numbers on either side that JSON does hold are calls of their own.
        for neighbour in (2**53, 2**53 + 2, float(2**53)):
            other = pending(kit.leash.authorize(WHO, "payments.create", {"account": neighbour, "amount": 10}))
            assert other.approval.id != asked.approval.id, neighbour
        again = allowed(kit.leash.authorize(WHO, "payments.create", {"account": "9007199254740993", "amount": 10}))
        assert again.approval_id == asked.approval.id
