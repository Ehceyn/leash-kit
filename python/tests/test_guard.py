"""The guard: authorize and run."""

from __future__ import annotations

import json

import pytest

from helpers import AGENT, USER, WHO, FlakyStore, allowed, bookkeeper, denied, fails, pending, setup, together
from leash_kit import Denied, Done, Leash, MemoryStore, Principal, call_digest


class TestAuthorize:
    def test_refuses_an_agent_that_has_no_grant_and_writes_that_down(self):
        kit = setup()
        decision = kit.leash.authorize(WHO, "invoices.read", {"id": 7})
        message = 'Agent "%s" has no grant to act for user "%s".' % (AGENT, USER)
        assert decision == Denied(action="invoices.read", code="no_grant", message=message)
        assert decision.to_dict() == {
            "status": "denied",
            "action": "invoices.read",
            "code": "no_grant",
            "message": message,
        }
        (entry,) = kit.entries()
        assert entry["type"] == "action.denied"
        assert (entry["agent"], entry["user"], entry["action"], entry["input"]) == (
            AGENT,
            USER,
            "invoices.read",
            {"id": 7},
        )
        assert entry["reason"] == {"code": "no_grant", "message": message}
        assert entry["inputDigest"] == call_digest("invoices.read", {"id": 7}, {"id": 7})
        assert "tenant" not in entry and "grant" not in entry

    def test_lets_through_what_a_rule_allows_and_records_the_call_before_and_after(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        decision = allowed(kit.leash.authorize(WHO, "invoices.read", {"id": 7}))
        assert (decision.grant_id, decision.rule, decision.action, decision.principal, decision.entry_id) == (
            grant.id,
            1,
            "invoices.read",
            WHO,
            "ev_0003",
        )
        assert decision.approval_id is None
        assert decision.to_dict() == {
            "status": "allowed",
            "action": "invoices.read",
            "principal": {"agentId": AGENT, "userId": USER},
            "grantId": grant.id,
            "rule": 1,
            "entryId": "ev_0003",
        }
        record = kit.entries()
        assert record[-1]["type"] == "action.allowed", "the call is on record before it runs"
        assert (record[-1]["grant"], record[-1]["rule"], record[-1]["input"], record[-1]["id"]) == (
            grant.id,
            1,
            {"id": 7},
            decision.entry_id,
        )

        decision.complete()
        decision.complete()
        decision.fail(RuntimeError("too late"))
        decision.release()
        record = kit.entries()
        assert [entry["type"] for entry in record] == ["grant.created", "action.allowed", "action.completed"]
        last = record[-1]
        assert (last["ref"], last["grant"], last["inputDigest"]) == (
            decision.entry_id,
            grant.id,
            record[1]["inputDigest"],
        )
        assert "input" not in last

    def test_records_a_failure_with_its_reason(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        decision = allowed(kit.leash.authorize(WHO, "invoices.read"))
        decision.fail(RuntimeError("the ledger is locked"))
        decision.complete()
        last = kit.entries()[-1]
        assert (last["type"], last["error"], last["ref"]) == (
            "action.failed",
            "the ledger is locked",
            decision.entry_id,
        )

    def test_records_a_failure_given_as_text_or_as_an_error_without_words(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        allowed(kit.leash.authorize(WHO, "invoices.read")).fail("the bank said no")
        assert kit.entries()[-1]["error"] == "the bank said no"
        allowed(kit.leash.authorize(WHO, "invoices.read")).fail(KeyError())
        assert kit.entries()[-1]["error"] == "KeyError"
        allowed(kit.leash.authorize(WHO, "invoices.read")).fail(ValueError("x" * 600 + "\ud800"))
        assert kit.entries()[-1]["error"] == "x" * 500 + "\u2026"
        assert kit.leash.record.verify().ok

    def test_refuses_by_rule_by_default_and_says_which(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        assert kit.leash.authorize(WHO, "payroll.run") == Denied(
            action="payroll.run",
            code="rule_denied",
            message='Rule 5 of the grant refuses "payroll.run". Note on the rule: Payroll is off limits.',
            grant_id=grant.id,
            rule=5,
        )
        assert kit.leash.authorize(WHO, "invoices.delete") == Denied(
            action="invoices.delete",
            code="not_allowed",
            message='No rule of the grant allows "invoices.delete".',
            grant_id=grant.id,
        )
        assert denied(kit.leash.authorize(WHO, "payments.create", {"amount": 10000.01})).rule == 4
        reasons = [
            (entry["reason"]["code"], entry["reason"].get("rule"), entry["grant"])
            for entry in kit.entries()
            if entry["type"] == "action.denied"
        ]
        assert reasons == [("rule_denied", 5, grant.id), ("not_allowed", None, grant.id), ("rule_denied", 4, grant.id)]

    def test_applies_the_grant_of_the_tenant_the_call_is_in_and_keeps_each_tenant_its_own_record(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(tenant_id="acme"))
        assert kit.leash.authorize(Principal(AGENT, USER, "acme"), "invoices.read").status == "allowed"
        assert denied(kit.leash.authorize(Principal(AGENT, USER, "globex"), "invoices.read")).code == "no_grant"
        assert denied(kit.leash.authorize(WHO, "invoices.read")).code == "no_grant"
        assert kit.types("acme") == ["grant.created", "action.allowed"]
        assert kit.types("globex") == ["action.denied"]
        assert kit.types() == ["action.denied"]
        assert kit.entries("acme")[0]["tenant"] == "acme" and kit.entries("acme")[0]["chain"] == "acme"
        for tenant_id in ("acme", "globex", None):
            assert kit.leash.record.verify(tenant_id=tenant_id).ok
        assert kit.leash.record.tenants() == ["", "acme", "globex"]

    def test_refuses_a_call_whose_arguments_it_cannot_read(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        loop: dict = {}
        loop["self"] = loop
        decision = denied(kit.leash.authorize(WHO, "invoices.read", loop))
        assert decision.code == "invalid_input"
        assert decision.message.startswith(
            "The arguments of the call could not be read: the value is nested too deeply"
        )
        last = kit.entries()[-1]
        assert last["reason"]["code"] == "invalid_input"
        assert "input" not in last
        for unreadable in ({1, 2}, b"bytes", object(), {1: "a key that is not text"}):
            assert denied(kit.leash.authorize(WHO, "invoices.read", {"x": unreadable})).code == "invalid_input"
        assert kit.leash.record.verify().ok

    def test_treats_a_call_without_input_as_a_call_with_no_arguments(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        allowed(kit.leash.authorize(WHO, "invoices.read"))
        allowed(kit.leash.authorize(WHO, "invoices.read", "just text"))
        allowed(kit.leash.authorize(WHO, "invoices.read", None))
        allowed(kit.leash.authorize(WHO, "invoices.read", {}))
        record = kit.entries()
        assert record[1]["input"] == {}
        assert record[2]["input"] == "just text"
        assert record[3]["input"] == {} and record[4]["input"] == {}
        assert record[1]["inputDigest"] == record[3]["inputDigest"] == record[4]["inputDigest"]
        assert record[1]["inputDigest"] == call_digest("invoices.read", {}, {})

    def test_reads_what_python_holds_the_way_json_would(self):
        import dataclasses
        import datetime
        import decimal
        import enum
        import uuid

        class Colour(enum.Enum):
            RED = "red"

        @dataclasses.dataclass
        class Line:
            amount: decimal.Decimal
            when: datetime.date

        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        given = {
            "tuple": (1, 2),
            "big": 10**21,
            "nan": float("nan"),
            "colour": Colour.RED,
            "id": uuid.UUID(int=7),
            "line": Line(decimal.Decimal("199.99"), datetime.date(2026, 12, 11)),
            "exact": decimal.Decimal("1e22"),
            "text": "half \ud83d a pair",
            "whole": 5.0,
        }
        allowed(kit.leash.authorize(WHO, "invoices.read", given))
        assert kit.entries()[-1]["input"] == {
            "tuple": [1, 2],
            "big": 1e21,
            "nan": None,
            "colour": "red",
            "id": "00000000-0000-0000-0000-000000000007",
            "line": {"amount": 199.99, "when": "2026-12-11"},
            "exact": 1e22,
            "text": "half \ufffd a pair",
            "whole": 5,
        }
        assert kit.leash.record.verify().ok

    def test_rejects_requests_that_are_malformed_without_recording_anything(self):
        kit = setup()
        with fails("invalid_request", "agent_id"):
            kit.leash.authorize(Principal("", USER), "a")
        with fails("invalid_request", "user_id"):
            kit.leash.authorize({"agent_id": AGENT}, "a")
        with fails("invalid_request", "principal"):
            kit.leash.authorize(None, "a")
        with fails("invalid_request", "principal"):
            kit.leash.authorize("agent-books", "a")
        with fails("invalid_request", "tenant_id"):
            kit.leash.authorize(Principal(AGENT, USER, ""), "a")
        with fails("invalid_request", "action name"):
            kit.leash.authorize(WHO, "not an action")
        with fails("invalid_request", "action name"):
            kit.leash.authorize(WHO, None)
        for wait in (-1, float("nan"), float("inf"), "soon", True, None):
            with fails("invalid_request", "wait_for_approval_ms must be a number of milliseconds, zero or more"):
                kit.leash.authorize(WHO, "a.b", wait_for_approval_ms=wait)
        assert kit.types() == []
        assert kit.leash.authorize({"agent_id": AGENT, "user_id": USER}, "a.b").status == "denied"


class TestLimits:
    def test_counts_calls_and_stops_at_the_maximum(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 3, "per": "day"}]))
        for _ in range(3):
            allowed(kit.leash.authorize(WHO, "invoices.read"))
        assert kit.leash.authorize(WHO, "invoices.read") == Denied(
            action="invoices.read",
            code="limit_exceeded",
            message=(
                "Limit 1 of the grant is reached: at most 3 actions per day (UTC). "
                "Used so far: 3. This call needs 1."
            ),
            grant_id=grant.id,
            limit=1,
        )
        kit.clock.set("2026-12-11T23:59:59.999Z")
        assert denied(kit.leash.authorize(WHO, "invoices.read")).code == "limit_exceeded"
        kit.clock.set("2026-12-12T00:00:00.000Z")
        allowed(kit.leash.authorize(WHO, "invoices.read"))

    def test_does_not_count_calls_that_were_refused(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 2, "per": "day"}]))
        for _ in range(5):
            denied(kit.leash.authorize(WHO, "payroll.run"))
        assert kit.leash.grants.usage(grant.id)[0].used == 0
        allowed(kit.leash.authorize(WHO, "invoices.read"))

    def test_caps_a_running_total_exactly(self):
        kit = setup()
        grant = kit.leash.grants.create(
            **bookkeeper(
                rules=[{"action": "payments.create", "effect": "allow"}],
                limits=[{"action": "payments.create", "max": 0.3, "per": "day", "sum": "amount"}],
            )
        )
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 0.1}))
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 0.2}))
        assert kit.leash.grants.usage(grant.id)[0].used == 0.3, "0.1 + 0.2 is exactly 0.3 here"
        over = denied(kit.leash.authorize(WHO, "payments.create", {"amount": 0.000001}))
        assert over.message == (
            'Limit 1 of the grant is reached: a total "amount" of at most 0.3 per day (UTC) for actions matching '
            '"payments.create". Used so far: 0.3. This call needs 0.000001.'
        )
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 0}))

    def test_refuses_a_call_it_cannot_measure_including_one_that_tries_a_negative_amount(self):
        kit = setup()
        grant = kit.leash.grants.create(
            **bookkeeper(
                rules=[{"action": "payments.create", "effect": "allow"}],
                limits=[{"action": "payments.create", "max": 100, "per": "day", "sum": "amount"}],
            )
        )
        unmeasurable = (
            {},
            {"amount": "50"},
            {"amount": -50},
            {"amount": None},
            {"amount": True},
            {"amount": float("inf")},
        )
        for given in unmeasurable:
            decision = denied(kit.leash.authorize(WHO, "payments.create", given))
            assert decision.code == "invalid_input", given
            assert decision.limit == 1
        assert kit.leash.grants.usage(grant.id)[0].used == 0, "a negative amount must not win back room under the cap"

    def test_never_lets_calls_from_many_threads_through_beyond_the_maximum(self):
        kit = setup()
        grant = kit.leash.grants.create(
            **bookkeeper(
                limits=[
                    {"max": 10, "per": "day"},
                    {"action": "payments.create", "max": 55, "per": "day", "sum": "amount"},
                ]
            )
        )
        reads = together(40, lambda n: kit.leash.authorize(WHO, "invoices.read"))
        assert sum(1 for decision in reads if decision.status == "allowed") == 10
        assert sum(1 for decision in reads if decision.status == "denied" and decision.code == "limit_exceeded") == 30
        assert kit.leash.grants.usage(grant.id)[0].used == 10

        other = kit.leash.grants.create(
            **bookkeeper(
                user_id="user-bob",
                rules=[{"action": "payments.create", "effect": "allow"}],
                limits=[{"max": 55, "per": "day", "sum": "amount"}],
            )
        )
        bob = Principal(AGENT, "user-bob")
        pays = together(30, lambda n: kit.leash.authorize(bob, "payments.create", {"amount": 10}))
        assert sum(1 for decision in pays if decision.status == "allowed") == 5, "5 payments of 10 fit under 55"
        assert kit.leash.grants.usage(other.id)[0].used == 50
        result = kit.leash.record.verify()
        assert result.ok and result.checked == 72
        assert kit.errors == []

    def test_counts_a_call_that_was_let_through_even_if_the_action_then_failed(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 2, "per": "day"}]))
        allowed(kit.leash.authorize(WHO, "invoices.read")).fail(RuntimeError("broke half way"))
        assert kit.leash.grants.usage(grant.id)[0].used == 1, "a failed action may have had effects"

    def test_gives_a_share_back_when_the_call_is_released(self):
        kit = setup()
        grant = kit.leash.grants.create(
            **bookkeeper(
                limits=[
                    {"max": 2, "per": "day"},
                    {"action": "payments.create", "max": 500, "per": "day", "sum": "amount"},
                ]
            )
        )
        decision = allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 400}))
        assert [item.used for item in kit.leash.grants.usage(grant.id)] == [1, 400]
        decision.release()
        decision.release()
        decision.complete()
        assert [item.used for item in kit.leash.grants.usage(grant.id)] == [0, 0]
        assert kit.types() == ["grant.created", "action.allowed", "action.released"]
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 500}))

    def test_settles_a_call_once_when_many_threads_try(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        decision = allowed(kit.leash.authorize(WHO, "invoices.read"))
        together(12, lambda n: decision.release() if n % 2 else decision.complete())
        assert len(kit.types()) == 3
        used = kit.leash.grants.usage(grant.id)[0].used
        assert used in (0, 1)
        assert (kit.types()[-1] == "action.released") == (used == 0)


class TestWhatTheRulesSee:
    def test_can_be_more_than_the_input_facts_the_product_looks_up(self):
        kit = setup()
        invoices = {"inv-1": {"total": 120, "supplier": "acme"}, "inv-2": {"total": 20000, "supplier": "acme"}}

        def facts(given, principal):
            invoice = invoices.get(given["invoiceId"], {})
            return {"amount": invoice.get("total"), "supplier": invoice.get("supplier"), "agent": principal.agent_id}

        kit.leash.define_action("invoices.pay", args=facts)
        kit.leash.grants.create(
            **bookkeeper(
                rules=[
                    {"action": "invoices.pay", "effect": "allow", "when": [{"arg": "amount", "op": "lte", "value": 500}]}
                ],
                limits=[{"max": 1000, "per": "day", "sum": "amount"}],
            )
        )
        allowed(kit.leash.authorize(WHO, "invoices.pay", {"invoiceId": "inv-1"}))
        assert denied(kit.leash.authorize(WHO, "invoices.pay", {"invoiceId": "inv-2"})).code == "not_allowed"
        assert denied(kit.leash.authorize(WHO, "invoices.pay", {"invoiceId": "inv-9"})).code == "not_allowed"
        first = kit.entries()[1]
        assert first["input"] == {"invoiceId": "inv-1"}
        assert first["args"] == {"amount": 120, "supplier": "acme", "agent": AGENT}
        assert first["inputDigest"] == call_digest(
            "invoices.pay", {"invoiceId": "inv-1"}, {"amount": 120, "supplier": "acme", "agent": AGENT}
        )

    def test_refuses_the_call_when_the_facts_cannot_be_worked_out(self):
        kit = setup()

        def unreachable(given, principal):
            raise ConnectionError("the ledger is unreachable")

        async def later(given, principal):
            return {"n": given["n"] * 2}

        kit.leash.define_action("a.fails", args=unreachable)
        kit.leash.define_action("a.text", args=lambda given, principal: "not an object")
        kit.leash.define_action("a.none", args=lambda given, principal: None)
        kit.leash.define_action("a.async", args=later)
        kit.leash.grants.create(
            **bookkeeper(
                rules=[{"action": "a.*", "effect": "allow", "when": [{"arg": "n", "op": "exists", "value": False}]}]
            )
        )
        # What went wrong inside the product's own function is for the product. The agent is told only that it failed.
        failed = denied(kit.leash.authorize(WHO, "a.fails"))
        assert (failed.code, failed.message) == (
            "invalid_input",
            'The arguments of the call could not be read: the action\'s "args" function failed.',
        )
        # What the kit itself has to say about the arguments is said.
        assert '"args" function must return a JSON object' in denied(kit.leash.authorize(WHO, "a.text")).message
        assert '"args" function must return a JSON object' in denied(kit.leash.authorize(WHO, "a.none")).message
        message = denied(kit.leash.authorize(WHO, "a.async", {"n": 2})).message
        assert '"args" function is async: use authorize_async or run_async' in message
        assert kit.types().count("action.denied") == 4
        assert [(context, str(error)) for error, context in kit.errors] == [("args", "the ledger is unreachable")]

    def test_does_not_tell_the_agent_what_went_wrong_inside_the_product(self):
        kit = setup()

        def unkept(given):
            raise ConnectionError("connect ECONNREFUSED db.internal:5432 password=hunter2")

        class Model:
            def model_dump(self, mode="python"):
                raise RuntimeError("secret-host.internal refused the connection")

        kit.leash.define_action("a.unkept", redact=unkept)
        kit.leash.grants.create(**bookkeeper(rules=[{"action": "*", "effect": "allow"}]))
        unread = denied(kit.leash.authorize(WHO, "a.unkept"))
        assert (unread.code, unread.message) == (
            "invalid_input",
            'The arguments of the call could not be read: the action\'s "redact" function failed.',
        )
        # The same for an input that cannot be read for a reason of its own.
        odd = denied(kit.leash.authorize(WHO, "invoices.read", {"model": Model()}))
        assert (odd.code, odd.message) == ("invalid_input", "The arguments of the call could not be read.")
        assert [(context, str(error)) for error, context in kit.errors] == [
            ("redact", "connect ECONNREFUSED db.internal:5432 password=hunter2"),
            ("reading the call", "secret-host.internal refused the connection"),
        ]
        recorded = json.dumps(kit.entries())
        for secret in ("hunter2", "secret-host", "ECONNREFUSED"):
            assert secret not in recorded
        # A value the kit cannot read is named by its kind, which says nothing about its content.
        kind = denied(kit.leash.authorize(WHO, "invoices.read", {"when": {1, 2}}))
        assert kind.message == "The arguments of the call could not be read: a value of type set cannot be read as JSON."

    def test_judges_the_call_as_it_was_sent_whatever_the_products_functions_do_to_what_they_are_handed(self):
        kit = setup()

        # Written carelessly: both change the object they were given.
        def redact(given):
            given["iban"] = "(left out)"
            return given

        def describe(given, args):
            del args["amount"]
            return "A payment"

        kit.leash.define_action("pay", redact=redact, describe=describe)
        kit.leash.grants.create(
            **bookkeeper(
                rules=[
                    {"action": "pay", "effect": "allow"},
                    {"action": "pay", "effect": "deny", "when": [{"arg": "iban", "op": "eq", "value": "BLOCKED"}]},
                    {"action": "pay", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
                ],
                limits=[{"action": "pay", "max": 100, "per": "day", "sum": "amount"}],
            )
        )
        blocked = denied(kit.leash.authorize(WHO, "pay", {"iban": "BLOCKED", "amount": 5}))
        assert (blocked.code, blocked.rule) == ("rule_denied", 2)
        assert kit.entries()[-1]["input"] == {"iban": "(left out)", "amount": 5}, "what is kept is what redact left"
        over = denied(kit.leash.authorize(WHO, "pay", {"iban": "DE02", "amount": 400}))
        assert over.code == "limit_exceeded", "the amount is still there to be added up"
        sent = {"iban": "DE02", "amount": 900}
        assert denied(kit.leash.authorize(WHO, "pay", dict(sent))).code == "limit_exceeded"
        assert kit.entries()[-1]["inputDigest"] == call_digest("pay", sent, sent), "the fingerprint is of the call as it was sent"

    def test_keeps_out_of_the_record_what_the_product_says_to_leave_out_and_still_fingerprints_the_real_input(self):
        kit = setup()
        kit.leash.define_action("payments.create", redact=lambda given: dict(given, iban="[redacted]"))
        with fails("invalid_grant", '"invoices.read" matches none of the actions this product defines'):
            kit.leash.grants.create(**bookkeeper())
        kit.leash.grants.create(**bookkeeper(), allow_unknown_actions=True)
        given = {"amount": 50, "iban": "NL91ABNA0417164300"}
        allowed(kit.leash.authorize(WHO, "payments.create", given))
        entry = kit.entries()[-1]
        assert entry["input"] == {"amount": 50, "iban": "[redacted]"}
        assert entry["inputDigest"] == call_digest("payments.create", given, given)
        assert "NL91ABNA0417164300" not in json.dumps(kit.entries())
        assert "NL91ABNA0417164300" not in json.dumps([item.value for item in kit.store.list("")])

    def test_refuses_the_call_when_what_must_be_left_out_cannot_be_worked_out(self):
        kit = setup()

        def broken(given):
            raise RuntimeError("no idea what to hide")

        kit.leash.define_action("payments.create", redact=broken)
        kit.leash.grants.create(**bookkeeper(), allow_unknown_actions=True)
        decision = denied(kit.leash.authorize(WHO, "payments.create", {"amount": 50, "iban": "NL91ABNA0417164300"}))
        assert decision.code == "invalid_input"
        assert "NL91ABNA0417164300" not in json.dumps(kit.entries())

    def test_leaves_an_input_that_is_too_large_out_of_the_record_and_still_fingerprints_it(self):
        kit = setup(max_stored_input_bytes=100)
        kit.leash.grants.create(**bookkeeper())
        given = {"id": 7, "attachment": "x" * 500}
        allowed(kit.leash.authorize(WHO, "invoices.read", given))
        entry = kit.entries()[-1]
        assert entry["input"] == {"_omitted": "too large to keep", "bytes": 524}
        assert entry["inputDigest"] == call_digest("invoices.read", given, given)

    def test_goes_on_without_the_words_when_describing_the_call_fails(self):
        kit = setup()

        def broken(given, args):
            raise RuntimeError("template missing")

        kit.leash.define_action("payments.create", describe=broken)
        kit.leash.define_action("invoices.pay", describe=lambda given, args: "Pay \ud83d" + "x" * 600)
        kit.leash.define_action("invoices.void", describe=lambda given, args: 42)
        kit.leash.grants.create(
            **bookkeeper(rules=[{"action": ["payments.create", "invoices.pay", "invoices.void"], "effect": "approve"}])
        )
        first = pending(kit.leash.authorize(WHO, "payments.create", {"amount": 900}))
        assert first.approval.summary is None
        assert kit.contexts() == ["describe"]
        second = pending(kit.leash.authorize(WHO, "invoices.pay", {"id": 1}))
        assert second.approval.summary == "Pay \ufffd" + "x" * 495
        assert pending(kit.leash.authorize(WHO, "invoices.void")).approval.summary is None


class TestRun:
    def test_runs_the_handler_only_when_the_call_is_allowed_and_hands_back_what_it_returned(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        ran = []
        done = kit.leash.run(WHO, "invoices.read", {"id": 7}, lambda: ran.append(1) or {"invoice": 7, "total": 120})
        assert isinstance(done, Done) and done.status == "done"
        assert done.value == {"invoice": 7, "total": 120}
        assert done.decision.rule == 1

        refused = kit.leash.run(WHO, "payroll.run", None, lambda: ran.append(1))
        assert refused.status == "denied"
        waiting = kit.leash.run(WHO, "payments.create", {"amount": 900}, lambda: ran.append(1))
        assert waiting.status == "pending"
        assert ran == [1]
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.denied",
            "approval.requested",
        ]

    def test_records_a_handler_that_raises_and_raises_its_error_on(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        failure = LookupError("no such invoice")

        def handler():
            raise failure

        with pytest.raises(LookupError) as raised:
            kit.leash.run(WHO, "invoices.read", None, handler)
        assert raised.value is failure
        last = kit.entries()[-1]
        assert (last["type"], last["error"]) == ("action.failed", "no such invoice")

    def test_records_a_handler_that_was_interrupted(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        def handler():
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            kit.leash.run(WHO, "invoices.read", None, handler)
        assert kit.types()[-1] == "action.failed"

    def test_lets_the_product_say_how_a_returned_value_should_be_recorded(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))

        def outcome(value):
            if value == "broken":
                raise RuntimeError("cannot tell")
            if value == "later":
                return "incomplete"
            return {"failed": "the bank said no"} if value == "bad" else "completed"

        for value in ("ok", "bad", "later", "broken"):
            result = kit.leash.run(WHO, "invoices.read", None, lambda value=value: value, outcome=outcome)
            assert isinstance(result, Done) and result.value == value
        closing = [entry for entry in kit.entries() if entry["type"] not in ("action.allowed", "grant.created")]
        assert [(entry["type"], entry.get("error")) for entry in closing] == [
            ("action.completed", None),
            ("action.failed", "the bank said no"),
            ("action.released", None),
            ("action.completed", None),
        ]
        assert kit.contexts() == ["outcome"]
        assert kit.leash.grants.usage(grant.id)[0].used == 3, "the released call gave its share back"

    def test_does_not_take_an_async_handler_and_does_not_charge_for_one(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))

        async def handler():
            return "never runs"

        with pytest.raises(TypeError, match="use run_async"):
            kit.leash.run(WHO, "invoices.read", None, handler)
        assert kit.types() == ["grant.created"]
        with pytest.raises(TypeError, match="use run_async"):
            kit.leash.run(WHO, "invoices.read", None, lambda: handler())
        assert kit.types() == ["grant.created", "action.allowed", "action.released"]
        assert kit.leash.grants.usage(grant.id)[0].used == 0


class TestWhenTheStoreFails:
    def test_does_not_run_the_action_if_the_call_cannot_be_put_on_record(self):
        store = FlakyStore()
        kit = setup(store)
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        store.down(lambda operation, target: operation == "append")
        ran = []
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.run(WHO, "invoices.read", None, lambda: ran.append(1))
        assert ran == [], "no record, no action"
        store.up()
        assert kit.leash.grants.usage(grant.id)[0].used == 0, "the share of the limit was given back"

    def test_does_not_run_the_action_if_the_grant_cannot_be_read(self):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        for broken in ("get", "put"):
            store.down(lambda operation, target, broken=broken: operation == broken)
            ran = []
            with pytest.raises(OSError, match="the database is down"):
                kit.leash.run(WHO, "invoices.read", None, lambda: ran.append(1))
            assert ran == []
            store.up()

    def test_refuses_rather_than_guesses_when_what_the_store_returns_is_not_what_was_stored(self):
        store = FlakyStore()
        kit = setup(store)
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        kit.leash.authorize(WHO, "invoices.read")
        usage = store.get("usage/%s" % grant.id)
        store.put("usage/%s" % grant.id, {"v": 1, "counters": "garbage"}, usage.version)
        with fails("store", "usage of a grant is not in the expected form"):
            kit.leash.authorize(WHO, "invoices.read")

        (item,) = store.list("grant/")
        store.put(item.key, dict(item.value, status="whatever"), item.version)
        with fails("store", "stored grant is not in the expected form"):
            kit.leash.authorize(WHO, "invoices.read")
        wrong = ({"v": True}, {"v": 2}, {"rules": "all"}, {"expiresAt": None}, {"expiresAt": "tomorrow"}, {"id": 7})
        for broken in wrong:
            current = store.get(item.key)
            store.put(item.key, dict(grant.to_dict(), **broken), current.version)
            with fails("store", "stored grant is not in the expected form"):
                kit.leash.authorize(WHO, "invoices.read")

    def test_still_returns_the_result_of_an_action_that_ran_when_only_the_closing_entry_could_not_be_written(self):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper())

        def handler():
            store.down(lambda operation, target: operation == "append")
            return "the invoice"

        result = kit.leash.run(WHO, "invoices.read", None, handler)
        store.up()
        assert isinstance(result, Done) and result.value == "the invoice"
        assert kit.contexts() == ["recording a completed action"]
        assert kit.types() == ["grant.created", "action.allowed"]

    def test_does_not_let_a_problem_in_on_record_or_notify_stop_anything(self):
        def listener(entry):
            raise RuntimeError("listener broke")

        def mailer(approval):
            raise RuntimeError("mail server down")

        kit = setup(on_record=listener, notify=mailer)
        kit.leash.grants.create(**bookkeeper())
        assert kit.leash.authorize(WHO, "invoices.read").status == "allowed"
        assert kit.leash.authorize(WHO, "payments.create", {"amount": 900}).status == "pending"
        assert "notify" in kit.contexts() and "on_record" in kit.contexts()
        assert kit.leash.record.verify().ok

    def test_says_so_when_notify_is_an_async_function(self):
        async def mailer(approval):
            pass

        kit = setup(notify=mailer)
        kit.leash.grants.create(**bookkeeper())
        assert kit.leash.authorize(WHO, "payments.create", {"amount": 900}).status == "pending"
        ((error, context),) = kit.errors
        assert context == "notify" and "must be a plain function" in str(error)


class TestSettingUp:
    def test_needs_a_store_a_sane_approval_lifetime_and_a_key_that_is_a_secret(self):
        with fails("invalid_request", "needs a store"):
            Leash(None)
        with fails("invalid_request", "needs a store"):
            Leash({})
        for ttl in (0, -5, float("nan"), "long", True):
            with fails("invalid_request", "approval_ttl_seconds"):
                Leash(MemoryStore(), approval_ttl_seconds=ttl)
        with fails("invalid_request", "at least 16 bytes"):
            Leash(MemoryStore(), record_key="short")
        with fails("invalid_request", "at least 16 bytes"):
            Leash(MemoryStore(), record_key=b"")
        with fails("invalid_request"):
            Leash(MemoryStore()).define_action("not valid")
        leash = Leash(MemoryStore()).define_action("a.b").define_action("c.d", title="C")
        assert leash.actions == ["a.b", "c.d"]

    def test_signs_the_record_when_given_a_key(self):
        for key in ("a secret that is long enough", b"a secret that is long enough"):
            kit = setup(record_key=key)
            kit.leash.grants.create(**bookkeeper())
            kit.leash.authorize(WHO, "invoices.read")
            assert all(entry["alg"] == "hmac-sha256" for entry in kit.entries())
            assert kit.leash.record.verify().ok

    def test_works_with_the_real_clock_and_real_ids(self):
        leash = Leash(MemoryStore())
        grant = leash.grants.create(**bookkeeper())
        assert grant.id.startswith("gr_") and len(grant.id) == 35
        decision = allowed(leash.authorize(WHO, "invoices.read"))
        decision.complete()
        entries = leash.record.read()
        assert [entry["type"] for entry in entries] == ["grant.created", "action.allowed", "action.completed"]
        assert entries[0]["time"] <= entries[-1]["time"] and entries[0]["time"].endswith("Z")
        assert leash.record.verify().ok

    def test_logs_problems_when_no_one_else_takes_them(self, caplog):
        def listener(entry):
            raise RuntimeError("listener broke")

        leash = Leash(MemoryStore(), on_record=listener)
        with caplog.at_level("ERROR", logger="leash_kit"):
            leash.grants.create(**bookkeeper())
        assert "on_record: listener broke" in caplog.text


class TestHowACallEnded:
    def test_records_a_failure_without_a_reason_as_a_failed_action_not_as_a_reason_that_says_nothing(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        # What an "outcome" function may hand back when it was written in a hurry.
        odd = [{}, {"failed": None}, {"failed": False}, {"failed": ""}, {"failed": 7}, "no such word", 42, None]
        for answer in odd:
            result = kit.leash.run(WHO, "invoices.read", None, lambda: "value", outcome=lambda value, answer=answer: answer)
            assert isinstance(result, Done)
        closing = [entry for entry in kit.entries() if entry["type"] not in ("action.allowed", "grant.created")]
        assert [(entry["type"], entry.get("error")) for entry in closing] == [("action.failed", "the action failed")] * len(odd)


class TestAStoredGrantThatIsNotWhatTheKitWrote:
    @staticmethod
    def tamper(kit, change):
        from leash_kit.util import keys

        key = keys.grant(AGENT, USER, None)
        item = kit.store.get(key)
        change(item.value)
        assert kit.store.put(key, item.value, item.version)

    def test_is_refused_and_never_half_understood(self):
        def effect(grant):
            grant["rules"][0]["effect"] = "permit"

        def names(grant):
            grant["rules"][0]["action"] = [7]

        def surprise(grant):
            grant["rules"][0]["surprise"] = True

        def operand(grant):
            grant["rules"] = [{"action": ["*"], "effect": "deny", "when": [{"arg": "amount", "op": "gt", "value": "a lot"}]}]

        def when(grant):
            grant["rules"] = [{"action": ["*"], "effect": "allow", "when": "always"}]

        def maximum(grant):
            grant["limits"] = [{"action": ["*"], "max": "many", "per": "day"}]

        def period(grant):
            grant["limits"] = [{"action": ["*"], "max": 5, "per": "fortnight"}]

        for change in (effect, names, surprise, operand, when, maximum, period):
            kit = setup()
            kit.leash.grants.create(**bookkeeper())
            self.tamper(kit, change)
            with fails("store", "a stored grant is not in the expected form"):
                kit.leash.authorize(WHO, "invoices.read")
            with fails("store"):
                kit.leash.grants.list()
            assert kit.types() == ["grant.created"], "nothing was let through, and nothing was written"

    def test_means_what_the_same_rule_means_when_a_person_writes_it(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        # An action given as text, as people may write it, where the kit stores a list.
        def as_text(grant):
            grant["rules"] = [{"action": "invoices.*", "effect": "allow"}]

        self.tamper(kit, as_text)
        allowed(kit.leash.authorize(WHO, "invoices.read"))
        assert denied(kit.leash.authorize(WHO, "payroll.run")).code == "not_allowed"
        assert kit.leash.grants.list()[0].rules == [{"action": ["invoices.*"], "effect": "allow"}]
