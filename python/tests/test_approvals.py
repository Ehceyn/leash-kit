"""Asking a person first."""

from __future__ import annotations

import threading
import time

import pytest

from helpers import AGENT, USER, WHO, FlakyStore, allowed, bookkeeper, denied, fails, pending, setup, together
from leash_kit import Approval, Denied, LeashError, Principal, call_digest

PAY = {"amount": 900, "to": "Acme Ltd"}
REASON = (
    'Rule 3 of the grant asks for a person\'s approval of "payments.create". '
    "Note on the rule: Payments above 500 need a person."
)


def pay(kit, given=None, **options):
    return kit.leash.authorize(WHO, "payments.create", PAY if given is None else given, **options)


def later(seconds, work):
    """Does the work from another thread after a moment, and keeps what went wrong."""
    problems = []

    def run():
        try:
            work()
        except BaseException as error:  # noqa: BLE001 - handed to the test
            problems.append(error)

    timer = threading.Timer(seconds, run)
    timer.daemon = True
    timer.start()
    return timer, problems


class TestAskingAPersonFirst:
    def test_holds_the_call_tells_the_product_and_says_so_in_the_record(self):
        told = []
        kit = setup(notify=told.append)
        grant = kit.leash.grants.create(**bookkeeper())
        decision = pending(pay(kit))
        assert decision.message == REASON + " Request ap_0003 is waiting for a decision until 2026-12-12T09:00:00.000Z."
        expected = Approval(
            id="ap_0003",
            grant_id=grant.id,
            agent_id=AGENT,
            user_id=USER,
            action="payments.create",
            input={"amount": 900, "to": "Acme Ltd"},
            input_digest=call_digest("payments.create", PAY, PAY),
            rule=3,
            reason=REASON,
            status="pending",
            requested_at="2026-12-11T09:00:00.000Z",
            expires_at="2026-12-12T09:00:00.000Z",
        )
        assert decision.approval == expected
        assert decision.approval.to_dict() == {
            "v": 1,
            "id": "ap_0003",
            "grantId": grant.id,
            "agentId": AGENT,
            "userId": USER,
            "action": "payments.create",
            "input": {"amount": 900, "to": "Acme Ltd"},
            "inputDigest": call_digest("payments.create", PAY, PAY),
            "rule": 3,
            "reason": REASON,
            "status": "pending",
            "requestedAt": "2026-12-11T09:00:00.000Z",
            "expiresAt": "2026-12-12T09:00:00.000Z",
        }
        assert decision.to_dict() == {
            "status": "pending",
            "action": "payments.create",
            "message": decision.message,
            "approval": decision.approval.to_dict(),
        }
        assert told == [expected]
        assert kit.leash.approvals.get("ap_0003") == expected
        assert kit.leash.approvals.list(status="pending") == [expected]
        (stored,) = kit.store.list("approval/")
        assert stored.value == expected.to_dict()

        entry = kit.entries()[-1]
        assert entry["type"] == "approval.requested"
        assert (entry["approval"], entry["grant"], entry["input"]) == ("ap_0003", grant.id, PAY)
        assert entry["reason"] == {"code": "approval_required", "message": REASON, "rule": 3}
        assert entry["detail"] == {"expiresAt": "2026-12-12T09:00:00.000Z"}

    def test_asks_once_however_often_the_agent_tries_again(self):
        told = []
        kit = setup(notify=told.append)
        kit.leash.grants.create(**bookkeeper())
        first = pending(pay(kit))
        for _ in range(5):
            assert pending(pay(kit)).approval.id == first.approval.id
        # The same call with its fields in another order is the same call.
        assert pending(pay(kit, {"to": "Acme Ltd", "amount": 900})).approval.id == first.approval.id
        # So is the same amount written as a float.
        assert pending(pay(kit, {"to": "Acme Ltd", "amount": 900.0})).approval.id == first.approval.id
        assert len(told) == 1
        assert kit.types() == ["grant.created", "approval.requested"]

    def test_asks_once_when_the_same_call_arrives_from_many_threads_at_the_same_moment(self):
        told = []
        kit = setup(notify=told.append)
        kit.leash.grants.create(**bookkeeper())
        decisions = together(25, lambda n: pay(kit))
        assert len({pending(decision).approval.id for decision in decisions}) == 1
        assert len(told) == 1
        assert kit.types() == ["grant.created", "approval.requested"]
        assert len(kit.leash.approvals.list()) == 1
        assert len(kit.store.list("approval-id/")) == 1, "no pointer is left behind by the calls that lost"

    def test_lets_the_approved_call_through_once_and_only_that_call(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        approved = kit.leash.approvals.approve(request.id, by="user-ada", note="Checked the invoice.")
        assert approved.to_dict() == dict(
            request.to_dict(),
            status="approved",
            decidedAt="2026-12-11T09:00:00.000Z",
            decidedBy="user-ada",
            note="Checked the invoice.",
        )
        assert (approved.decided_by, approved.decided_at, approved.note) == (
            "user-ada",
            "2026-12-11T09:00:00.000Z",
            "Checked the invoice.",
        )

        # A different amount, or a different payee, is a different call.
        assert pending(pay(kit, {"amount": 901, "to": "Acme Ltd"})).approval.id != request.id
        assert pending(pay(kit, {"amount": 900, "to": "Mallory"})).approval.id != request.id

        decision = allowed(pay(kit))
        assert (decision.rule, decision.approval_id, decision.grant_id) == (3, request.id, grant.id)
        assert decision.to_dict()["approvalId"] == request.id
        entry = kit.entries()[-1]
        assert (entry["type"], entry["approval"], entry["approvedBy"], entry["rule"]) == (
            "action.allowed",
            request.id,
            "user-ada",
            3,
        )
        used = kit.leash.approvals.get(request.id)
        assert (used.status, used.used_at) == ("used", "2026-12-11T09:00:00.000Z")

        # The approval is spent. The same call again needs a new one.
        again = pending(pay(kit)).approval
        assert again.id != request.id
        assert kit.leash.approvals.get(request.id) is None, "the spent request made way for the new one"
        assert kit.types() == [
            "grant.created",
            "approval.requested",
            "approval.approved",
            "approval.requested",
            "approval.requested",
            "action.allowed",
            "approval.requested",
        ]
        assert kit.leash.record.verify().ok

    def test_carries_an_approved_call_out_exactly_once_when_many_threads_retry_it_at_the_same_moment(self):
        for _ in range(5):
            kit = setup()
            kit.leash.grants.create(**bookkeeper(limits=[{"max": 100, "per": "day"}]))
            request = pending(pay(kit)).approval
            kit.leash.approvals.approve(request.id, by="user-ada")
            decisions = together(25, lambda n: pay(kit))
            assert sum(1 for decision in decisions if decision.status == "allowed") == 1
            waiting = [pending(decision).approval.id for decision in decisions if decision.status == "pending"]
            assert len(waiting) == 24
            assert len(set(waiting)) == 1, "the others all wait on one new request"
            assert kit.leash.grants.usage(kit.leash.grants.find(WHO).id)[0].used == 1
            assert kit.leash.record.verify().ok
            assert kit.errors == []

    def test_refuses_the_call_when_the_person_says_no_and_keeps_refusing_it(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        rejected = kit.leash.approvals.reject(request.id, by="user-ada", note="Wrong supplier.")
        assert rejected.status == "rejected"
        for _ in range(2):
            assert pay(kit) == Denied(
                action="payments.create",
                code="approval_rejected",
                message="user-ada rejected this call (request %s). Note: Wrong supplier." % request.id,
                grant_id=grant.id,
                rule=3,
            )
        assert kit.entries()[-1]["reason"]["code"] == "approval_rejected"
        # After the request's lifetime the agent may ask again.
        kit.clock.forward(86400)
        assert pending(pay(kit)).approval.id != request.id

    def test_does_not_let_anyone_decide_twice_or_decide_what_is_not_there(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        kit.leash.approvals.approve(request.id, by="user-ada")
        with fails("wrong_state", "cannot be decided: it is already approved"):
            kit.leash.approvals.approve(request.id, by="user-ada")
        with fails("wrong_state", "already approved"):
            kit.leash.approvals.reject(request.id, by="user-ada")
        with fails("not_found", "There is no approval request ap_nope"):
            kit.leash.approvals.approve("ap_nope", by="user-ada")
        with fails("invalid_request", "by must be a non-empty string"):
            kit.leash.approvals.approve(request.id, by=None)
        with fails("invalid_request", "by must be a non-empty string"):
            kit.leash.approvals.approve(request.id, by="")
        with fails("invalid_request", "note"):
            kit.leash.approvals.reject(request.id, by="user-ada", note="x" * 501)
        with fails("invalid_request", "note"):
            kit.leash.approvals.reject(request.id, by="user-ada", note=7)
        with pytest.raises(TypeError):
            kit.leash.approvals.approve(request.id)
        assert kit.leash.approvals.get("ap_nope") is None

    def test_lets_one_of_several_people_who_decide_at_the_same_moment_win(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval

        def decide(n):
            try:
                if n % 3 == 1:
                    return kit.leash.approvals.reject(request.id, by="user-%d" % n)
                return kit.leash.approvals.approve(request.id, by="user-%d" % n)
            except LeashError as error:
                return error.code

        results = together(9, decide)
        assert sum(1 for result in results if isinstance(result, Approval)) == 1
        assert [result for result in results if not isinstance(result, Approval)] == ["wrong_state"] * 8
        assert sum(1 for kind in kit.types() if kind in ("approval.approved", "approval.rejected")) == 1

    def test_does_not_let_the_agent_approve_its_own_request(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        with fails("invalid_request", "An agent cannot decide its own request"):
            kit.leash.approvals.approve(request.id, by=AGENT)
        assert kit.leash.approvals.get(request.id).status == "pending"

    def test_lets_a_request_run_out_of_time_whether_or_not_it_was_approved(self):
        kit = setup(approval_ttl_seconds=600)
        kit.leash.grants.create(**bookkeeper())
        first = pending(pay(kit)).approval
        assert first.expires_at == "2026-12-11T09:10:00.000Z"
        kit.clock.forward(599)
        assert pending(pay(kit)).approval.id == first.id
        kit.clock.forward(1)
        with fails("wrong_state", "already expired"):
            kit.leash.approvals.approve(first.id, by="user-ada")

        second = pending(pay(kit)).approval
        assert second.id != first.id
        kit.leash.approvals.approve(second.id, by="user-ada")
        kit.clock.forward(600)
        third = pending(pay(kit)).approval
        assert third.id != second.id, "an approval nobody used in time no longer counts"
        assert kit.types() == [
            "grant.created",
            "approval.requested",
            "approval.expired",
            "approval.requested",
            "approval.approved",
            "approval.expired",
            "approval.requested",
        ]

    def test_does_not_ask_a_person_about_a_call_the_limits_would_stop_anyway(self):
        kit = setup()
        kit.leash.grants.create(
            **bookkeeper(limits=[{"action": "payments.create", "max": 1000, "per": "day", "sum": "amount"}])
        )
        pay(kit, {"amount": 400})
        assert denied(pay(kit)).code == "limit_exceeded"
        assert kit.types() == ["grant.created", "action.allowed", "action.denied"]

    def test_checks_the_limits_again_when_the_approved_call_comes_back(self):
        kit = setup()
        grant = kit.leash.grants.create(
            **bookkeeper(limits=[{"action": "payments.create", "max": 1000, "per": "day", "sum": "amount"}])
        )
        request = pending(pay(kit)).approval
        kit.leash.approvals.approve(request.id, by="user-ada")
        pay(kit, {"amount": 400})
        assert denied(pay(kit)).code == "limit_exceeded"
        assert kit.leash.approvals.get(request.id).status == "approved", "the approval was not spent on a refused call"
        assert kit.leash.grants.usage(grant.id)[0].used == 400

    def test_gives_the_approval_back_when_the_call_is_released(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        kit.leash.approvals.approve(request.id, by="user-ada")
        allowed(pay(kit)).release()
        back = kit.leash.approvals.get(request.id)
        assert back.status == "approved" and back.used_at is None
        assert pay(kit).status == "allowed"
        assert kit.leash.approvals.get(request.id).status == "used"

    def test_binds_the_approval_to_the_facts_the_rules_saw_not_only_to_the_input(self):
        kit = setup()
        invoices = {"inv-1": 900}
        kit.leash.define_action(
            "invoices.pay",
            args=lambda given, principal: {"amount": invoices.get(given["invoiceId"])},
            describe=lambda given, args: "Pay invoice %s: %s" % (given["invoiceId"], args["amount"]),
        )
        kit.leash.grants.create(
            **bookkeeper(
                rules=[
                    {"action": "invoices.pay", "effect": "allow"},
                    {"action": "invoices.pay", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
                ]
            )
        )

        def call():
            return kit.leash.authorize(WHO, "invoices.pay", {"invoiceId": "inv-1"})

        request = pending(call()).approval
        assert request.summary == "Pay invoice inv-1: 900"
        assert request.args == {"amount": 900}
        assert request.to_dict()["args"] == {"amount": 900} and request.to_dict()["summary"] == request.summary
        kit.leash.approvals.approve(request.id, by="user-ada")
        # The invoice is changed after the person looked at it. Their yes was for 900.
        invoices["inv-1"] = 9000
        changed = pending(call()).approval
        assert changed.id != request.id
        assert changed.summary == "Pay invoice inv-1: 9000"
        invoices["inv-1"] = 900
        assert call().status == "allowed"

    def test_keeps_out_of_the_request_what_the_product_says_must_not_be_kept(self):
        kit = setup()

        def broken(given, args):
            raise RuntimeError("template broke")

        kit.leash.define_action("payments.create", redact=lambda given: dict(given, card="[redacted]"), describe=broken)
        kit.leash.grants.create(**bookkeeper(), allow_unknown_actions=True)
        given = {"amount": 900, "card": "4111111111111111"}
        request = pending(kit.leash.authorize(WHO, "payments.create", given)).approval
        assert request.input == {"amount": 900, "card": "[redacted]"}
        assert request.input_digest == call_digest("payments.create", given, given)
        assert request.summary is None and "summary" not in request.to_dict()
        assert kit.contexts() == ["describe"]
        assert "4111111111111111" not in repr([item.value for item in kit.store.list("")])

    def test_keeps_an_input_that_is_nothing_as_nothing(self):
        kit = setup()
        kit.leash.define_action("payments.create", redact=lambda given: None)
        kit.leash.grants.create(**bookkeeper(), allow_unknown_actions=True)
        request = pending(kit.leash.authorize(WHO, "payments.create", {"amount": 900, "card": "4111"})).approval
        assert request.input is None
        assert request.to_dict()["input"] is None
        (stored,) = kit.store.list("approval/")
        assert "input" in stored.value and stored.value["input"] is None
        assert kit.entries()[-1]["input"] is None and "input" in kit.entries()[-1]
        approved = kit.leash.approvals.approve(request.id, by="user-ada")
        assert "input" in approved.to_dict()
        (stored,) = kit.store.list("approval/")
        assert "input" in stored.value, "deciding a request must not lose its input"
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 900, "card": "4111"})).release()
        (stored,) = kit.store.list("approval/")
        assert stored.value["status"] == "approved" and "input" in stored.value
        assert kit.leash.record.verify().ok


class TestApprovalsAndTheOffSwitch:
    def test_cancels_open_requests_when_the_grant_is_revoked(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        still_open = pending(pay(kit)).approval
        yes = pending(pay(kit, {"amount": 700})).approval
        kit.leash.approvals.approve(yes.id, by="user-ada")
        kit.leash.grants.revoke(grant.id, by="user-ada", reason="Lost trust.")
        assert kit.leash.approvals.get(still_open.id).status == "cancelled"
        assert kit.leash.approvals.get(yes.id).status == "cancelled"
        with fails("wrong_state", "already cancelled"):
            kit.leash.approvals.approve(still_open.id, by="user-ada")
        cancelled = [entry for entry in kit.entries() if entry["type"] == "approval.cancelled"]
        assert [(entry["approval"], entry["by"], entry["note"]) for entry in cancelled] == [
            (still_open.id, "user-ada", "The grant was revoked."),
            (yes.id, "user-ada", "The grant was revoked."),
        ]
        assert denied(pay(kit, {"amount": 700})).code == "grant_revoked"

    def test_does_not_count_a_yes_given_while_the_grant_is_paused_until_it_is_resumed(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        kit.leash.grants.suspend(grant.id, by="user-ada")
        kit.leash.approvals.approve(request.id, by="user-ada")
        assert denied(pay(kit)).code == "grant_suspended"
        assert kit.leash.approvals.get(request.id).status == "approved"
        kit.leash.grants.resume(grant.id, by="user-ada")
        assert pay(kit).status == "allowed"

    def test_does_not_approve_a_request_whose_grant_is_gone(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        # The grant is revoked behind the kit's back, so its requests were not cancelled.
        (item,) = kit.store.list("grant/")
        kit.store.put(item.key, dict(item.value, status="revoked"), item.version)
        with fails("wrong_state", "cannot be approved: the grant it belongs to was revoked"):
            kit.leash.approvals.approve(request.id, by="user-ada")
        assert kit.leash.approvals.get(request.id).status == "cancelled"
        assert kit.types()[-1] == "approval.cancelled"
        assert grant.status == "active", "what was handed out earlier does not change"

    def test_does_not_open_a_request_for_a_grant_that_was_revoked_a_moment_ago(self):
        # The grant is revoked between the moment the guard read it and the moment the request is stored.
        store = FlakyStore()
        kit = setup(store)
        grant = kit.leash.grants.create(**bookkeeper())
        done = []

        def before(operation, target):
            if operation == "put" and target.startswith("approval-id/") and not done:
                done.append(True)
                kit.leash.grants.revoke(grant.id, by="user-ada")

        store.before = before
        assert denied(pay(kit)).code == "grant_revoked"
        assert done == [True]
        assert kit.leash.approvals.list(status="pending") == []
        assert [approval.status for approval in kit.leash.approvals.list()] == ["cancelled"]
        cancelled = [entry for entry in kit.entries() if entry["type"] == "approval.cancelled"]
        assert [entry.get("by") for entry in cancelled] == ["user-ada"]
        assert "grant.revoked" in kit.types()
        assert kit.leash.record.verify().ok


class TestWaitingForTheDecision:
    def test_answers_as_soon_as_the_person_approves(self):
        timers = []
        kit = setup(
            notify=lambda approval: timers.append(
                later(0.05, lambda: kit.leash.approvals.approve(approval.id, by="user-ada"))
            )
        )
        kit.leash.grants.create(**bookkeeper())
        started = time.monotonic()
        decision = pay(kit, wait_for_approval_ms=10000)
        assert decision.status == "allowed"
        assert time.monotonic() - started < 5, "the wait ended with the decision, not with the time limit"
        assert timers[0][1] == []

    def test_answers_as_soon_as_the_person_says_no(self):
        timers = []
        kit = setup(
            notify=lambda approval: timers.append(
                later(0.05, lambda: kit.leash.approvals.reject(approval.id, by="user-ada"))
            )
        )
        kit.leash.grants.create(**bookkeeper())
        assert denied(pay(kit, wait_for_approval_ms=10000)).code == "approval_rejected"
        assert timers[0][1] == []

    def test_wakes_at_once_when_the_decision_is_made_in_the_same_process(self):
        timers = []
        kit = setup(
            approval_poll_ms=60000,
            notify=lambda approval: timers.append(
                later(0.05, lambda: kit.leash.approvals.approve(approval.id, by="user-ada"))
            ),
        )
        kit.leash.grants.create(**bookkeeper())
        started = time.monotonic()
        assert pay(kit, wait_for_approval_ms=30000).status == "allowed"
        assert time.monotonic() - started < 10, "the waiting call was woken, it did not sleep until it looked again"

    def test_answers_pending_when_nobody_decides_in_time(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        started = time.monotonic()
        decision = pay(kit, wait_for_approval_ms=80)
        took = time.monotonic() - started
        assert decision.status == "pending"
        assert 0.07 <= took < 5, "waited %.3f s" % took

    def test_notices_a_decision_made_by_another_process(self):
        # Two kits on one store stand for two processes on one database.
        kit = setup()
        other = setup(kit.store)
        kit.leash.grants.create(**bookkeeper())

        def decide():
            (request,) = other.leash.approvals.list(status="pending")
            other.leash.approvals.approve(request.id, by="user-ada")

        timer, problems = later(0.05, decide)
        assert pay(kit, wait_for_approval_ms=10000).status == "allowed"
        timer.join()
        assert problems == []

    def test_stops_the_call_if_the_grant_is_paused_or_revoked_during_the_wait_even_if_the_person_then_says_yes(self):
        for stop in ("suspend", "revoke"):
            timers = []

            def interfere(approval, stop=stop):
                (grant,) = kit.leash.grants.list()
                if stop == "suspend":
                    kit.leash.grants.suspend(grant.id, by="user-ada")
                    kit.leash.approvals.approve(approval.id, by="user-ada")
                else:
                    kit.leash.grants.revoke(grant.id, by="user-ada")

            kit = setup(notify=lambda approval: timers.append(later(0.05, lambda: interfere(approval))))
            kit.leash.grants.create(**bookkeeper())
            decision = denied(pay(kit, wait_for_approval_ms=10000))
            assert decision.code == ("grant_suspended" if stop == "suspend" else "grant_revoked")
            assert kit.leash.approvals.list(status="pending") == [], "no request is left open"
            assert timers[0][1] == []

    def test_many_calls_can_wait_for_one_decision(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        timer, problems = later(0.1, lambda: kit.leash.approvals.approve(request.id, by="user-ada"))
        decisions = together(8, lambda n: pay(kit, wait_for_approval_ms=400))
        timer.join()
        assert problems == []
        assert sum(1 for decision in decisions if decision.status == "allowed") == 1, "one yes, one call"
        assert all(decision.status in ("allowed", "pending") for decision in decisions)
        assert kit.leash._ctx is not None and kit.leash.approvals._waiters == {}, "nobody is left waiting"


class TestKeepingTheListOfRequestsTidy:
    def test_lists_by_grant_by_tenant_and_by_status_oldest_first(self):
        kit = setup()
        a = kit.leash.grants.create(**bookkeeper(tenant_id="acme"))
        kit.leash.grants.create(**bookkeeper(tenant_id="globex"))
        acme = Principal(AGENT, USER, "acme")
        first = pending(kit.leash.authorize(acme, "payments.create", PAY)).approval
        kit.clock.forward(1)
        second = pending(kit.leash.authorize(acme, "payments.create", {"amount": 800})).approval
        kit.clock.forward(1)
        third = pending(kit.leash.authorize(Principal(AGENT, USER, "globex"), "payments.create", PAY)).approval
        kit.leash.approvals.reject(second.id, by="user-ada")

        def ids(**query):
            return [item.id for item in kit.leash.approvals.list(**query)]

        assert ids() == [first.id, second.id, third.id]
        assert ids(tenant_id="acme") == [first.id, second.id]
        assert ids(grant_id=a.id) == [first.id, second.id]
        assert ids(grant_id=a.id, status="pending") == [first.id]
        assert ids(status="rejected") == [second.id]
        assert ids(grant_id="gr_nope") == []
        assert third.tenant_id == "globex" and third.to_dict()["tenantId"] == "globex"

    def test_marks_requests_that_ran_out_of_time_and_later_clears_them_away(self):
        kit = setup(approval_ttl_seconds=600)
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        kit.clock.forward(600)
        assert [(item.id, item.status) for item in kit.leash.approvals.list()] == [(request.id, "expired")]
        assert kit.leash.approvals.list(status="pending") == []
        kit.clock.forward(600)
        assert len(kit.leash.approvals.list()) == 1, "kept for one more lifetime"
        kit.clock.forward(1)
        assert kit.leash.approvals.list() == []
        assert kit.store.list("approval") == [], "nothing of the request is left in the store"
        assert kit.types() == ["grant.created", "approval.requested", "approval.expired"]


class TestApprovalsWhenTheStoreFails:
    def test_does_not_count_a_yes_that_could_not_be_put_on_record(self):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        store.down(lambda operation, target: operation == "append" and target == "approval.approved")
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.approvals.approve(request.id, by="user-ada")
        store.up()
        assert kit.leash.approvals.get(request.id).status == "pending"
        assert kit.leash.approvals.get(request.id).decided_by is None
        assert pay(kit).status == "pending"

    def test_keeps_a_no_even_if_it_could_not_be_put_on_record(self):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        store.down(lambda operation, target: operation == "append" and target == "approval.rejected")
        with pytest.raises(OSError, match="the database is down"):
            kit.leash.approvals.reject(request.id, by="user-ada")
        store.up()
        assert kit.leash.approvals.get(request.id).status == "rejected"

    def test_leaves_no_request_behind_that_is_not_on_record(self):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper())
        store.down(lambda operation, target: operation == "append" and target == "approval.requested")
        with pytest.raises(OSError, match="the database is down"):
            pay(kit)
        store.up()
        assert store.list("approval") == []

    def test_gives_the_approval_back_when_the_approved_call_could_not_be_put_on_record(self):
        store = FlakyStore()
        kit = setup(store)
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        request = pending(pay(kit)).approval
        kit.leash.approvals.approve(request.id, by="user-ada")
        store.down(lambda operation, target: operation == "append" and target == "action.allowed")
        with pytest.raises(OSError, match="the database is down"):
            pay(kit)
        store.up()
        assert kit.leash.approvals.get(request.id).status == "approved", "the yes is still there to be used"
        assert kit.leash.grants.usage(grant.id)[0].used == 0
        assert pay(kit).status == "allowed"

    def test_refuses_rather_than_guesses_when_a_stored_request_is_not_one(self):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        request = pending(pay(kit)).approval
        (item,) = kit.store.list("approval/")
        for broken in ({"status": "maybe"}, {"expiresAt": "soon"}, {"v": 2}, {"inputDigest": None}):
            current = kit.store.get(item.key)
            kit.store.put(item.key, dict(request.to_dict(), **broken), current.version)
            with fails("store", "stored approval request is not in the expected form"):
                pay(kit)
            with fails("store", "stored approval request is not in the expected form"):
                kit.leash.approvals.get(request.id)
            with fails("store", "stored approval request is not in the expected form"):
                kit.leash.approvals.list()
