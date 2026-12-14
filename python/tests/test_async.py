"""The async side: the same guard from an event loop, and what happens when the caller is cancelled."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import sys
import threading
import time

import pytest

from leash_kit import Done, Pending

from helpers import USER, WHO, FlakyStore, allowed, bookkeeper, denied, pending, python, setup

CANCELLED = "the call was cancelled while the action was being carried out"


def run(main):
    """Runs a coroutine function on a fresh asyncio loop, and fails on anything the loop had to report by itself."""
    reported = []

    async def wrapper():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context))
        return await main()

    result = asyncio.run(wrapper())
    assert reported == [], reported
    return result


class Gate:
    """Holds up the first store operation that matches, until the test opens the gate."""

    def __init__(self, store, operation, target=None, then=None):
        self.entered = threading.Event()
        self.open = threading.Event()
        lock = threading.Lock()
        taken = []

        def before(found_operation, found_target):
            if found_operation != operation or (target is not None and found_target != target):
                return
            with lock:
                if taken:
                    return
                taken.append(True)
            self.entered.set()
            assert self.open.wait(30), "the test never opened the gate"
            if then is not None:
                raise then

        store.before = before

    def open_after(self, seconds):
        timer = threading.Timer(seconds, self.open.set)
        timer.daemon = True
        timer.start()


async def reached(event, sleep=asyncio.sleep):
    """Waits, without holding up the loop, until a thread has set the event."""
    for _ in range(10000):
        if event.is_set():
            return
        await sleep(0.002)
    raise AssertionError("the store was never reached")


def limited(kit, maximum=5):
    return kit.leash.grants.create(**bookkeeper(limits=[{"max": maximum, "per": "day"}]))


def used(kit, grant):
    return kit.leash.grants.usage(grant.id)[0].used


@pytest.fixture(params=["asyncio alone", "asyncio with anyio loaded"])
def loop_kind(request, monkeypatch):
    """Runs a test twice: once as if anyio were not installed, once with it loaded."""
    if request.param == "asyncio alone":
        monkeypatch.setitem(sys.modules, "anyio", None)
    else:
        pytest.importorskip("anyio")
    return request.param


class TestTheGuardFromAsyncCode:
    def test_answers_as_the_plain_guard_does(self, loop_kind):
        kit = setup()
        grant = limited(kit)

        async def main():
            leash = kit.leash
            first = allowed(await leash.authorize_async(WHO, "invoices.read", {"id": 7}))
            await first.complete_async()
            await first.complete_async()
            second = allowed(await leash.authorize_async(WHO, "invoices.read"))
            await second.fail_async(RuntimeError("the ledger was closed"))
            third = allowed(await leash.authorize_async({"agent_id": WHO.agent_id, "user_id": USER}, "invoices.read"))
            await third.release_async()
            refused = denied(await leash.authorize_async(WHO, "payroll.run"))
            asked = pending(await leash.authorize_async(WHO, "payments.create", {"amount": 900}))
            return first, refused, asked

        first, refused, asked = run(main)
        assert (first.grant_id, first.rule, first.principal) == (grant.id, 1, WHO)
        assert (refused.code, refused.rule) == ("rule_denied", 5)
        assert asked.approval.status == "pending"
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.failed",
            "action.allowed",
            "action.released",
            "action.denied",
            "approval.requested",
        ]
        assert kit.entries()[4]["error"] == "the ledger was closed"
        assert used(kit, grant) == 2
        assert kit.errors == []

    def test_gives_the_same_record_as_the_plain_guard(self):
        def story(kit, call):
            kit.leash.grants.create(**bookkeeper(limits=[{"max": 2, "per": "day"}]))
            call(kit.leash, "invoices.read", {"id": 1})
            call(kit.leash, "payroll.run", None)
            call(kit.leash, "payments.create", {"amount": 900})
            call(kit.leash, "invoices.read", {"id": 2})
            call(kit.leash, "invoices.read", {"id": 3})
            return kit.entries()

        plain = story(setup(), lambda leash, action, given: leash.authorize(WHO, action, given))
        from_async = story(
            setup(), lambda leash, action, given: asyncio.run(leash.authorize_async(WHO, action, given))
        )
        assert from_async == plain
        assert [entry["type"] for entry in plain][-1] == "action.denied"

    def test_checks_what_it_is_given_before_anything_else(self):
        kit = setup()
        limited(kit)

        async def main():
            leash = kit.leash
            for bad in [None, "agent-books", {"agent_id": "a"}]:
                with pytest.raises(Exception) as raised:
                    await leash.authorize_async(bad, "invoices.read")
                assert getattr(raised.value, "code", None) == "invalid_request"
            with pytest.raises(Exception) as raised:
                await leash.authorize_async(WHO, "not an action")
            assert getattr(raised.value, "code", None) == "invalid_request"
            with pytest.raises(Exception) as raised:
                await leash.authorize_async(WHO, "invoices.read", wait_for_approval_ms=-1)
            assert "wait_for_approval_ms" in str(raised.value)
            unreadable = await leash.authorize_async(WHO, "invoices.read", {"raw": b"bytes"})
            assert denied(unreadable).code == "invalid_input"

        run(main)
        assert kit.types() == ["grant.created", "action.denied"]

    def test_keeps_the_stores_work_off_the_event_loop_and_the_products_functions_on_it(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        store_threads = set()
        function_threads = set()

        def note(given):
            function_threads.add(threading.get_ident())
            return given

        async def facts(given, principal):
            function_threads.add(threading.get_ident())
            await asyncio.sleep(0)
            return {"amount": given["amount"], "who": principal.user_id}

        kit.leash.define_action("payments.create", args=facts, describe=lambda given, args: note("Pay"), redact=note)
        store.before = lambda operation, target: store_threads.add(threading.get_ident())

        async def main():
            loop_thread = threading.get_ident()
            decision = await kit.leash.run_async(WHO, "payments.create", {"amount": 5}, lambda: note("paid"))
            asked = await kit.leash.authorize_async(WHO, "payments.create", {"amount": 900})
            return loop_thread, decision, asked

        loop_thread, decision, asked = run(main)
        assert isinstance(decision, Done) and decision.value == "paid"
        assert pending(asked).approval.summary == "Pay"
        assert pending(asked).approval.args == {"amount": 900, "who": USER}
        assert store_threads and loop_thread not in store_threads
        assert function_threads == {loop_thread}

    def test_carries_the_callers_context_into_the_stores_work(self, loop_kind):
        request_id = contextvars.ContextVar("request_id", default="none")
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        seen = []
        store.before = lambda operation, target: seen.append(request_id.get())

        async def main():
            request_id.set("req-7")
            decision = allowed(await kit.leash.authorize_async(WHO, "invoices.read"))
            await decision.complete_async()

        run(main)
        assert seen and set(seen) == {"req-7"}

    def test_takes_async_functions_for_what_the_rules_see_the_summary_and_what_is_kept(self):
        kit = setup()
        limited(kit)
        order = []

        async def facts(given, principal):
            await asyncio.sleep(0.01)
            order.append("args")
            return {"amount": given["amount"] * 100}

        async def words(given, args):
            await asyncio.sleep(0)
            order.append("describe")
            return "Pay %d" % args["amount"]

        async def kept(given):
            await asyncio.sleep(0)
            order.append("redact")
            return {"amount": given["amount"], "iban": "(removed)"}

        kit.leash.define_action("payments.create", args=facts, describe=words, redact=kept)

        async def main():
            small = await kit.leash.authorize_async(WHO, "payments.create", {"amount": 5, "iban": "NL00"})
            large = await kit.leash.authorize_async(WHO, "payments.create", {"amount": 6, "iban": "NL00"})
            return small, large

        small, large = run(main)
        allowed(small)
        request = pending(large).approval
        assert (request.summary, request.args) == ("Pay 600", {"amount": 600})
        assert request.input == {"amount": 6, "iban": "(removed)"}
        assert order == ["args", "redact", "describe"] * 2
        assert kit.entries()[1]["input"] == {"amount": 5, "iban": "(removed)"}

    def test_refuses_the_call_when_an_async_function_of_the_product_fails(self):
        kit = setup()
        limited(kit)

        async def broken(given, principal):
            raise ValueError("no such invoice")

        async def no_words(given, args):
            raise ValueError("no words")

        kit.leash.define_action("payments.create", args=broken)
        kit.leash.define_action("invoices.read", describe=no_words)

        async def main():
            refused = await kit.leash.authorize_async(WHO, "payments.create", {"amount": 5})
            fine = await kit.leash.authorize_async(WHO, "invoices.read")
            return refused, fine

        refused, fine = run(main)
        assert denied(refused).code == "invalid_input"
        assert refused.message == 'The arguments of the call could not be read: the action\'s "args" function failed.'
        allowed(fine)
        assert [(context, str(error)) for error, context in kit.errors] == [
            ("args", "no such invoice"),
            ("describe", "no words"),
        ]

    def test_runs_a_handler_and_records_how_it_ended(self, loop_kind):
        kit = setup()
        grant = limited(kit)

        async def main():
            leash = kit.leash

            async def pay():
                await asyncio.sleep(0.01)
                return {"paid": True}

            done = await leash.run_async(WHO, "payments.create", {"amount": 5}, pay)
            plain = await leash.run_async(WHO, "invoices.read", {}, lambda: [1, 2])
            partial = await leash.run_async(WHO, "invoices.read", {}, functools.partial(pay))
            skipped = await leash.run_async(WHO, "invoices.read", {}, pay, outcome=lambda value: "incomplete")
            failed = await leash.run_async(WHO, "invoices.read", {}, pay, outcome=lambda value: {"failed": "bounced"})
            refused = await leash.run_async(WHO, "payroll.run", {}, pay)
            asked = await leash.run_async(WHO, "payments.create", {"amount": 900}, pay)

            async def breaks():
                raise OSError("the bank is down")

            with pytest.raises(OSError, match="the bank is down"):
                await leash.run_async(WHO, "invoices.read", {}, breaks)
            return done, plain, partial, skipped, failed, refused, asked

        done, plain, partial, skipped, failed, refused, asked = run(main)
        assert isinstance(done, Done) and done.status == "done"
        assert (done.value, done.decision.action) == ({"paid": True}, "payments.create")
        assert plain.value == [1, 2] and partial.value == {"paid": True}
        assert skipped.status == "done" and failed.status == "done"
        assert denied(refused).code == "rule_denied"
        assert isinstance(asked, Pending)
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.released",
            "action.allowed",
            "action.failed",
            "action.denied",
            "approval.requested",
            "action.allowed",
            "action.failed",
        ]
        assert [entry.get("error") for entry in kit.entries() if entry["type"] == "action.failed"] == [
            "bounced",
            "the bank is down",
        ]
        assert used(kit, grant) == 5
        assert kit.errors == []

    def test_never_runs_the_handler_of_a_call_that_is_not_allowed(self):
        kit = setup()
        limited(kit, 1)
        ran = []

        async def handler():
            ran.append(True)

        async def main():
            await kit.leash.run_async(WHO, "invoices.read", {}, handler)
            return [
                await kit.leash.run_async(WHO, "invoices.read", {}, handler),
                await kit.leash.run_async(WHO, "payroll.run", {}, handler),
                await kit.leash.run_async(Principal_other(), "invoices.read", {}, handler),
            ]

        results = run(main)
        assert [result.code for result in results] == ["limit_exceeded", "rule_denied", "no_grant"]
        assert ran == [True]

    def test_lets_no_more_through_than_the_limit_however_many_ask_at_once(self, loop_kind):
        kit = setup()
        grant = limited(kit, 10)

        async def main():
            return await asyncio.gather(*[kit.leash.authorize_async(WHO, "invoices.read", {"n": n}) for n in range(60)])

        decisions = run(main)
        assert sum(1 for decision in decisions if decision.status == "allowed") == 10
        assert {decision.code for decision in decisions if decision.status == "denied"} == {"limit_exceeded"}
        assert used(kit, grant) == 10
        assert kit.leash.record.verify().ok and kit.leash.record.verify().checked == 61

    def test_raises_when_the_check_could_not_be_completed_and_takes_nothing(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        store.down(lambda operation, target: operation == "append")

        async def main():
            with pytest.raises(OSError, match="the database is down"):
                await kit.leash.authorize_async(WHO, "invoices.read")
            ran = []
            with pytest.raises(OSError, match="the database is down"):
                await kit.leash.run_async(WHO, "invoices.read", {}, lambda: ran.append(True))
            assert ran == [], "no record, no action"

        run(main)
        store.up()
        assert used(kit, grant) == 0
        assert kit.types() == ["grant.created"]

    def test_keeps_the_handlers_result_when_its_end_cannot_be_recorded(self):
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        store.down(lambda operation, target: operation == "append" and target == "action.completed")

        async def main():
            return await kit.leash.run_async(WHO, "invoices.read", {}, lambda: "the invoices")

        done = run(main)
        assert done.value == "the invoices"
        assert kit.contexts() == ["recording a completed action"]

    def test_does_not_need_anyio(self):
        code = (
            "import asyncio, sys\n"
            "from leash_kit import Leash, MemoryStore, Principal\n"
            "leash = Leash(MemoryStore())\n"
            "leash.grants.create(agent_id='a', user_id='u', rules=[{'action': '*', 'effect': 'allow'}])\n"
            "async def main():\n"
            "    done = await leash.run_async(Principal('a', 'u'), 'x.y', {}, lambda: 5)\n"
            "    return done.value\n"
            "assert asyncio.run(main()) == 5\n"
            "import leash_kit.http, leash_kit.identity, leash_kit.testing, leash_kit.cli\n"
            "loaded = sorted(name for name in sys.modules if name.split('.')[0] in ('anyio', 'mcp', 'pydantic', 'trio'))\n"
            "assert loaded == [], loaded\n"
            "print('fine')\n"
        )
        result = python("-c", code)
        assert (result.returncode, result.stdout.strip()) == (0, b"fine"), result.stderr.decode("utf-8", "replace")


def Principal_other():
    from leash_kit import Principal

    return Principal("agent-unknown", USER)


class TestWaitingForAPersonFromAsyncCode:
    def test_waits_without_holding_up_the_event_loop_and_asks_once(self, loop_kind):
        kit = setup()
        limited(kit)
        ticks = []

        async def main():
            async def ticker():
                while True:
                    ticks.append(time.monotonic())
                    await asyncio.sleep(0.005)

            ticking = asyncio.ensure_future(ticker())
            waiting = asyncio.ensure_future(
                kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=20000)
            )
            while not kit.leash.approvals.list(status="pending"):
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.08)
            assert not waiting.done()
            (request,) = kit.leash.approvals.list(status="pending")
            kit.leash.approvals.approve(request.id, by=USER)
            started = time.monotonic()
            decision = await asyncio.wait_for(waiting, 10)
            ticking.cancel()
            return request, decision, time.monotonic() - started

        request, decision, took = run(main)
        assert allowed(decision).approval_id == request.id
        assert took < 2
        assert len(ticks) > 5
        assert max(later - earlier for earlier, later in zip(ticks, ticks[1:])) < 1, "the loop kept turning"
        assert kit.types() == ["grant.created", "approval.requested", "approval.approved", "action.allowed"]

    def test_answers_pending_when_nobody_decides_in_time(self):
        kit = setup()
        limited(kit)

        async def main():
            started = time.monotonic()
            decision = await kit.leash.authorize_async(
                WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=150
            )
            return decision, time.monotonic() - started

        decision, took = run(main)
        assert pending(decision).approval.status == "pending"
        assert 0.14 <= took < 3
        assert kit.types() == ["grant.created", "approval.requested"]

    def test_answers_when_the_person_says_no_or_the_grant_is_revoked(self):
        for stop in ("reject", "revoke"):
            kit = setup()
            grant = limited(kit)

            async def main():
                waiting = asyncio.ensure_future(
                    kit.leash.run_async(WHO, "payments.create", {"amount": 900}, lambda: "paid", wait_for_approval_ms=20000)
                )
                while not kit.leash.approvals.list(status="pending"):
                    await asyncio.sleep(0.005)
                (request,) = kit.leash.approvals.list(status="pending")
                if stop == "reject":
                    kit.leash.approvals.reject(request.id, by=USER, note="Not this month.")
                else:
                    kit.leash.grants.revoke(grant.id, by=USER)
                return await asyncio.wait_for(waiting, 10)

            decision = denied(run(main))
            if stop == "reject":
                assert decision.code == "approval_rejected" and "Not this month." in decision.message
            else:
                assert decision.code == "grant_revoked"

    def test_runs_the_handler_once_the_person_has_approved(self):
        kit = setup()
        limited(kit)
        ran = []

        async def main():
            async def pay():
                ran.append("paid")
                return "receipt"

            waiting = asyncio.ensure_future(
                kit.leash.run_async(WHO, "payments.create", {"amount": 900}, pay, wait_for_approval_ms=20000)
            )
            while not kit.leash.approvals.list(status="pending"):
                await asyncio.sleep(0.005)
            assert ran == []
            (request,) = kit.leash.approvals.list(status="pending")
            kit.leash.approvals.approve(request.id, by="user-grace")
            return await asyncio.wait_for(waiting, 10)

        done = run(main)
        assert done.value == "receipt" and ran == ["paid"]
        assert kit.types()[-2:] == ["action.allowed", "action.completed"]
        assert kit.entries()[-2]["approvedBy"] == "user-grace"


class TestWhenTheCallerIsCancelled:
    def test_waits_for_work_that_has_started_and_gives_back_what_the_call_took(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            task = asyncio.ensure_future(kit.leash.authorize_async(WHO, "invoices.read"))
            await reached(gate.entered)
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done(), "work that has started is waited for"
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done(), "however often the caller is cancelled"
            gate.open.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled()

        run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.released"]
        assert used(kit, grant) == 0
        assert kit.errors == []

    def test_gives_the_approval_back_too(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        request = pending(kit.leash.authorize(WHO, "payments.create", {"amount": 900})).approval
        kit.leash.approvals.approve(request.id, by=USER)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            task = asyncio.ensure_future(kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}))
            await reached(gate.entered)
            task.cancel()
            gate.open.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        run(main)
        assert kit.leash.approvals.get(request.id).status == "approved", "the approval can still be used"
        assert kit.types()[-2:] == ["action.allowed", "action.released"]
        allowed(kit.leash.authorize(WHO, "payments.create", {"amount": 900}))
        assert kit.leash.approvals.get(request.id).status == "used"

    def test_lets_a_timeout_end_as_a_timeout(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            gate.open_after(0.3)
            started = time.monotonic()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(kit.leash.authorize_async(WHO, "invoices.read"), 0.05)
            assert time.monotonic() - started >= 0.25, "the work was waited for"
            if hasattr(asyncio, "timeout"):
                with pytest.raises(asyncio.TimeoutError):
                    async with asyncio.timeout(0.05):
                        await kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=20000)
                # The task is not left marked as cancelled: it can go on to other work.
                assert asyncio.current_task().cancelling() == 0
                allowed(await kit.leash.authorize_async(WHO, "invoices.read"))

        run(main)
        assert kit.types()[:3] == ["grant.created", "action.allowed", "action.released"]
        assert used(kit, grant) == (1 if hasattr(asyncio, "timeout") else 0)

    def test_stops_waiting_for_a_person_at_once_and_leaves_the_request_open(self, loop_kind):
        kit = setup()
        limited(kit)

        async def main():
            task = asyncio.ensure_future(
                kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=60000)
            )
            while not kit.leash.approvals.list(status="pending"):
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.03)
            started = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return time.monotonic() - started

        assert run(main) < 2
        assert kit.types() == ["grant.created", "approval.requested"]
        assert [request.status for request in kit.leash.approvals.list()] == ["pending"]

    def test_records_nothing_for_a_call_cancelled_while_its_arguments_were_read(self, loop_kind):
        kit = setup()
        grant = limited(kit)
        reading = []

        async def slow(given, principal):
            reading.append(True)
            await asyncio.sleep(60)
            return given

        kit.leash.define_action("invoices.read", args=slow)

        async def main():
            task = asyncio.ensure_future(kit.leash.authorize_async(WHO, "invoices.read"))
            while not reading:
                await asyncio.sleep(0.002)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        run(main)
        assert kit.types() == ["grant.created"]
        assert used(kit, grant) == 0

    def test_records_a_handler_that_was_cancelled_as_failed(self, loop_kind):
        kit = setup()
        grant = limited(kit)

        async def main():
            started = asyncio.Event()

            async def handler():
                started.set()
                await asyncio.sleep(60)

            task = asyncio.ensure_future(kit.leash.run_async(WHO, "invoices.read", {}, handler))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(kit.leash.run_async(WHO, "invoices.read", {}, handler), 0.05)

        run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.failed", "action.allowed", "action.failed"]
        assert [entry["error"] for entry in kit.entries() if entry["type"] == "action.failed"] == [CANCELLED] * 2
        assert used(kit, grant) == 2, "whether the action took effect is not known, so its share stays taken"
        assert kit.errors == []

    def test_still_records_how_the_action_ended_when_cancelled_at_that_moment(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        gate = Gate(store, "append", "action.completed")

        async def main():
            task = asyncio.ensure_future(kit.leash.run_async(WHO, "invoices.read", {}, lambda: "done"))
            await reached(gate.entered)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            gate.open.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.completed"]

    def test_reports_the_cancellation_not_the_stores_failure_when_both_happen(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed", then=OSError("the database is down"))

        async def main():
            task = asyncio.ensure_future(kit.leash.authorize_async(WHO, "invoices.read"))
            await reached(gate.entered)
            task.cancel()
            gate.open.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.05)

        run(main)
        store.up()
        assert kit.types() == ["grant.created"]
        assert used(kit, grant) == 0

    def test_says_so_when_giving_back_fails(self, loop_kind):
        store = FlakyStore()
        kit = setup(store)
        limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            task = asyncio.ensure_future(kit.leash.authorize_async(WHO, "invoices.read"))
            await reached(gate.entered)
            task.cancel()
            # The record takes the entry that lets the call through, and nothing after it.
            store.before = lambda operation, target: (_ for _ in ()).throw(OSError("the database is down")) if (
                operation == "append" and target == "action.released"
            ) else None
            gate.open.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        run(main)
        assert kit.types() == ["grant.created", "action.allowed"]
        assert kit.contexts() == ["recording a released action"]


class TestWithAnyioOnAsyncio:
    def test_a_cancel_scope_that_runs_out_waits_for_the_work_then_gets_its_way(self):
        anyio = pytest.importorskip("anyio")
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            gate.open_after(0.3)
            started = time.monotonic()
            with anyio.move_on_after(0.05) as scope:
                await kit.leash.authorize_async(WHO, "invoices.read")
                pytest.fail("the cancellation was lost")
            assert scope.cancelled_caught
            assert time.monotonic() - started >= 0.25
            with pytest.raises(TimeoutError):
                with anyio.fail_after(0.05):
                    await kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=20000)
            allowed(await kit.leash.authorize_async(WHO, "invoices.read"))

        anyio.run(main)
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.released",
            "approval.requested",
            "action.allowed",
        ]
        assert used(kit, grant) == 1
        assert kit.errors == []

    def test_a_cancelled_task_group_records_the_handler_as_failed(self):
        anyio = pytest.importorskip("anyio")
        kit = setup()
        limited(kit)
        results = []

        async def main():
            started = anyio.Event()

            async def handler():
                started.set()
                await anyio.sleep(60)

            async def call():
                results.append(await kit.leash.run_async(WHO, "invoices.read", {}, handler))

            async with anyio.create_task_group() as group:
                group.start_soon(call)
                await started.wait()
                group.cancel_scope.cancel()

        anyio.run(main)
        assert results == []
        assert kit.types() == ["grant.created", "action.allowed", "action.failed"]
        assert kit.entries()[-1]["error"] == CANCELLED

    def test_a_cancel_scope_cancelled_by_hand_while_the_store_works(self):
        anyio = pytest.importorskip("anyio")
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            scope = anyio.CancelScope()
            tasks = []

            async def call():
                tasks.append(asyncio.current_task())
                with scope:
                    await kit.leash.authorize_async(WHO, "invoices.read")
                    pytest.fail("the cancellation was lost")

            async with anyio.create_task_group() as group:
                group.start_soon(call)
                await reached(gate.entered, anyio.sleep)
                scope.cancel()
                await anyio.sleep(0.05)
                assert not tasks[0].done()
                if hasattr(tasks[0], "cancelling"):
                    # anyio cancels a task again and again until it gives way. The scope is kept out instead.
                    assert tasks[0].cancelling() == 0
                gate.open.set()
            assert scope.cancelled_caught

        anyio.run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.released"]
        assert used(kit, grant) == 0


class TestOnTrio:
    def test_guards_calls(self):
        trio = pytest.importorskip("trio")
        pytest.importorskip("anyio")
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        threads = set()
        store.before = lambda operation, target: threads.add(threading.get_ident())

        async def main():
            async def facts(given, principal):
                await trio.sleep(0)
                return dict(given, checked=True)

            kit.leash.define_action("invoices.read", args=facts)
            decision = allowed(await kit.leash.authorize_async(WHO, "invoices.read", {"id": 1}))
            await decision.complete_async()

            async def handler():
                await trio.sleep(0.01)
                return "read"

            done = await kit.leash.run_async(WHO, "invoices.read", {"id": 2}, handler)
            refused = await kit.leash.run_async(WHO, "payroll.run", {}, handler)
            return threading.get_ident(), done, refused

        loop_thread, done, refused = trio.run(main)
        assert done.value == "read" and denied(refused).code == "rule_denied"
        assert threads and loop_thread not in threads
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.completed",
            "action.denied",
        ]
        assert kit.entries()[1]["args"] == {"id": 1, "checked": True}
        assert used(kit, grant) == 2

    def test_waits_for_a_person(self):
        trio = pytest.importorskip("trio")
        pytest.importorskip("anyio")
        kit = setup()
        limited(kit)

        async def main():
            results = []

            async def call():
                results.append(
                    await kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=20000)
                )

            async with trio.open_nursery() as nursery:
                nursery.start_soon(call)
                while not kit.leash.approvals.list(status="pending"):
                    await trio.sleep(0.005)
                (request,) = kit.leash.approvals.list(status="pending")
                kit.leash.approvals.approve(request.id, by=USER)
            return results[0]

        allowed(trio.run(main))
        assert kit.types() == ["grant.created", "approval.requested", "approval.approved", "action.allowed"]

    def test_a_cancelled_caller_gives_back_what_the_call_took(self):
        trio = pytest.importorskip("trio")
        pytest.importorskip("anyio")
        store = FlakyStore()
        kit = setup(store)
        grant = limited(kit)
        gate = Gate(store, "append", "action.allowed")

        async def main():
            gate.open_after(0.3)
            started = time.monotonic()
            with trio.move_on_after(0.05) as scope:
                await kit.leash.authorize_async(WHO, "invoices.read")
                pytest.fail("the cancellation was lost")
            assert scope.cancelled_caught
            assert time.monotonic() - started >= 0.25

            with trio.move_on_after(0.05) as waiting:
                await kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=20000)
            assert waiting.cancelled_caught

        trio.run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.released", "approval.requested"]
        assert used(kit, grant) == 0
        assert kit.errors == []

    def test_a_cancelled_handler_is_recorded_as_failed(self):
        trio = pytest.importorskip("trio")
        pytest.importorskip("anyio")
        kit = setup()
        limited(kit)

        async def main():
            async def handler():
                await trio.sleep(60)

            with trio.move_on_after(0.05) as scope:
                await kit.leash.run_async(WHO, "invoices.read", {}, handler)
            assert scope.cancelled_caught

        trio.run(main)
        assert kit.types() == ["grant.created", "action.allowed", "action.failed"]
        assert kit.entries()[-1]["error"] == CANCELLED

    def test_says_what_is_missing_when_anyio_is_not_installed(self, monkeypatch):
        trio = pytest.importorskip("trio")
        kit = setup()
        limited(kit)
        monkeypatch.setitem(sys.modules, "anyio", None)

        async def main():
            await kit.leash.authorize_async(WHO, "invoices.read")

        with pytest.raises(RuntimeError, match="anyio for other event loops"):
            trio.run(main)
        assert kit.types() == ["grant.created"]


class TestWaitingAnswersTheSameWithAndWithoutAwait:
    """What a call that waits for a person answers must not depend on how it was made."""

    @pytest.mark.parametrize("meanwhile", ["nothing", "suspend", "suspend then approve", "approve", "reject", "revoke"])
    def test_whatever_happens_to_the_grant_or_the_request_meanwhile(self, meanwhile):
        answers = []
        for flavour in ("plain", "async"):
            timers = []

            def interfere(approval):
                (grant,) = kit.leash.grants.list()
                if meanwhile.startswith("suspend"):
                    kit.leash.grants.suspend(grant.id, by=USER)
                if meanwhile.endswith("approve"):
                    kit.leash.approvals.approve(approval.id, by=USER)
                if meanwhile == "reject":
                    kit.leash.approvals.reject(approval.id, by=USER)
                if meanwhile == "revoke":
                    kit.leash.grants.revoke(grant.id, by=USER)

            def notify(approval):
                timer = threading.Timer(0.05, interfere, [approval])
                timer.daemon = True
                timer.start()
                timers.append(timer)

            kit = setup(notify=notify)
            limited(kit)
            if flavour == "plain":
                decision = kit.leash.authorize(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=400)
            else:
                decision = run(
                    lambda: kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=400)
                )
            for timer in timers:
                timer.join(10)
            assert kit.errors == []
            answers.append((decision.status, getattr(decision, "code", None), kit.types()))
        plain, with_await = answers
        assert plain == with_await
        expected = {
            "nothing": ("pending", None, ["grant.created", "approval.requested"]),
            # A grant that is paused is not looked at again while the call waits: the request stays open.
            "suspend": ("pending", None, ["grant.created", "approval.requested", "grant.suspended"]),
            "suspend then approve": (
                "denied",
                "grant_suspended",
                ["grant.created", "approval.requested", "grant.suspended", "approval.approved", "action.denied"],
            ),
            "approve": ("allowed", None, ["grant.created", "approval.requested", "approval.approved", "action.allowed"]),
            "reject": ("denied", "approval_rejected", ["grant.created", "approval.requested", "approval.rejected", "action.denied"]),
            "revoke": ("denied", "grant_revoked", ["grant.created", "approval.requested", "grant.revoked", "approval.cancelled", "action.denied"]),
        }[meanwhile]
        assert plain == expected

    def test_looks_at_the_request_and_not_at_everything_again_while_it_waits(self):
        counts = []
        for wait_ms in (0, 300):
            store = FlakyStore()
            kit = setup(store)
            limited(kit)
            reads = []
            store.before = lambda operation, target, reads=reads: reads.append((operation, target))
            decision = run(
                lambda: kit.leash.authorize_async(WHO, "payments.create", {"amount": 900}, wait_for_approval_ms=wait_ms)
            )
            assert pending(decision).approval.status == "pending"
            assert kit.types() == ["grant.created", "approval.requested"]
            gets = [target for operation, target in reads if operation == "get"]
            counts.append(
                (
                    len([target for target in gets if target.startswith("grant/")]),
                    len([target for target in gets if target.startswith("usage/")]),
                    len([target for target in gets if target.startswith("approval/")]),
                )
            )
        (grant_reads, usage_reads, request_reads), (grant_later, usage_later, request_later) = counts
        assert (grant_later, usage_later) == (grant_reads, usage_reads), "the grant and its totals are not read again on every look"
        assert request_later > request_reads + 3, "the request is what is looked at while waiting"
