"""The guard.

Every action an agent wants to carry out goes through ``authorize`` (or
``run``, which also records how the action ended):

1. Who is calling, and do they hold a grant that is in force?
2. What do the grant's rules say: allow, ask a person, or refuse?
3. Is there room left under the grant's limits?
4. If a person must approve: has one, for exactly this call?
5. Write it down. Only then may the action run.

If any step cannot be completed, the action does not run.
"""

from __future__ import annotations

import datetime
import inspect
import logging
import threading
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from typing import Any, Optional, Union

from . import _aio
from ._context import RETRIES, Context
from .approvals import Approvals, ApprovalState, CallForApproval
from .canonical import NotJson, canonicalize, digest_of_json, is_number, to_json, well_formed
from .errors import LeashError
from .grants import Grants
from .limits import (
    Charge,
    Unmeasurable,
    add_charges,
    first_exceeded,
    limit_id,
    limit_message,
    plan_charges,
    read_counters,
    subtract_charges,
)
from .policy import check_action_name, evaluate_rules
from .record import RecordLog, read_key
from .store import Store
from .types import Allowed, Approval, Decision, Denied, Done, Pending, Principal, check_principal
from .util import compact, error_text, iso_time, keys, new_id

__all__ = ["Leash"]

_log = logging.getLogger("leash_kit")


def _report(error: BaseException, context: str) -> None:
    _log.error("%s: %s", context, error, exc_info=error)


@dataclass
class _Action:
    """What the product says about one of its actions."""

    title: Optional[str]
    args: Optional[Callable[[Any, Principal], Any]]
    describe: Optional[Callable[[Any, dict[str, Any]], Any]]
    redact: Optional[Callable[[Any], Any]]


@dataclass
class _Call:
    """What is known about a call once its arguments have been read."""

    input: Any
    args: dict[str, Any]
    digest: str
    #: Fields for record entries about this call.
    entry: dict[str, Any]
    #: The input and arguments as the kit may keep them.
    kept_input: Any
    kept_args: Optional[dict[str, Any]]
    summary: Optional[str]


@dataclass(frozen=True)
class _Decided:
    """The answer that ``_decide_steps`` ended with."""

    decision: Decision


class _ProductError(Exception):
    """A failure of one of the product's own functions. What it says is for the product, never for the agent."""

    def __init__(self, what: str, failure: BaseException) -> None:
        super().__init__('the action\'s "%s" function failed' % what)
        self.what = what
        self.failure = failure


class _Asked:
    """One of the product's functions, to be called by whoever drives ``_read_call``."""

    __slots__ = ("function", "arguments", "what")

    def __init__(self, function: Callable[..., Any], arguments: tuple[Any, ...], what: str) -> None:
        self.function = function
        self.arguments = arguments
        self.what = what


def _close(value: Any) -> None:
    close = getattr(value, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - nothing to do about a coroutine that will not close
            pass


def _drive(steps: Generator[_Asked, Any, _Call]) -> _Call:
    """Runs ``_read_call``, calling the product's functions as plain functions."""
    try:
        asked = next(steps)
        while True:
            try:
                value = asked.function(*asked.arguments)
            except Exception as error:
                asked = steps.throw(_ProductError(asked.what, error))
                continue
            if inspect.isawaitable(value):
                # The function handed back work that has not run, and nothing here can run it.
                _close(value)
                asked = steps.throw(
                    NotJson('the action\'s "%s" function is async: use authorize_async or run_async' % asked.what)
                )
                continue
            asked = steps.send(value)
    except StopIteration as done:
        return done.value


async def _drive_async(steps: Generator[_Asked, Any, _Call]) -> _Call:
    """Runs ``_read_call``, waiting for the product's functions when they are async."""
    try:
        asked = next(steps)
        while True:
            try:
                value = asked.function(*asked.arguments)
                if inspect.isawaitable(value):
                    value = await value
            except Exception as error:
                asked = steps.throw(_ProductError(asked.what, error))
            else:
                asked = steps.send(value)
    except StopIteration as done:
        return done.value
    finally:
        steps.close()


class _Once:
    """Lets the first of several callers through, also when they come from different threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._taken = False

    def first(self) -> bool:
        with self._lock:
            if self._taken:
                return False
            self._taken = True
            return True


def _grant_refusal(grant: Optional[dict[str, Any]], agent_id: str, user_id: str, now: str) -> Optional[tuple[str, str]]:
    if grant is None:
        return ("no_grant", 'Agent "%s" has no grant to act for user "%s".' % (agent_id, user_id))
    if grant["status"] == "revoked":
        return ("grant_revoked", 'The grant of agent "%s" was revoked.' % agent_id)
    if grant["status"] == "suspended":
        return ("grant_suspended", 'The grant of agent "%s" is suspended.' % agent_id)
    expires_at = grant.get("expiresAt")
    if expires_at is not None and expires_at <= now:
        return ("grant_expired", 'The grant of agent "%s" expired on %s.' % (agent_id, expires_at))
    return None


class Leash:
    """Limits, approvals, a record and an off switch for agents that act inside your product.

    ``store``: where grants, approval requests, usage and the record are kept.

    ``record_key``: a secret that signs every entry of the record
    (HMAC-SHA-256). With it, someone who can write to the store but does not
    have the key cannot forge entries. At least 16 bytes; 32 random bytes is a
    good key. Text is read as UTF-8.

    ``approval_ttl_seconds``: how long an approval request stays open, and an
    approval stays usable. Default one day.

    ``notify``: called with a new ``Approval`` that is waiting, so the product
    can tell the person: an e-mail, a push message, a badge in the interface.
    The agent's call waits for this function, so start slow work and return.
    A plain function, not an async one.

    ``on_record``: called with every entry after it is added to the record.
    For alerts, or to copy entries elsewhere.

    ``on_error``: called with problems that must not stop the call in
    progress, as ``on_error(error, context)``. By default they are logged to
    the ``leash_kit`` logger.

    ``now``: the clock, returning a ``datetime`` with a time zone. For tests.

    ``max_stored_input_bytes``: inputs larger than this are left out of the
    record and of approval requests; their fingerprint is still kept.

    ``approval_poll_ms``: how often a call that waits for approval looks again.

    ``ids``: makes ids. For tests that need the same ids on every run; leave
    it out otherwise.
    """

    def __init__(
        self,
        store: Store,
        *,
        record_key: Union[str, bytes, None] = None,
        approval_ttl_seconds: float = 86400,
        notify: Optional[Callable[[Approval], None]] = None,
        on_record: Optional[Callable[[dict[str, Any]], None]] = None,
        on_error: Optional[Callable[[BaseException, str], None]] = None,
        now: Optional[Callable[[], datetime.datetime]] = None,
        max_stored_input_bytes: int = 32768,
        approval_poll_ms: float = 1000,
        ids: Optional[Callable[[str], str]] = None,
    ) -> None:
        if store is None or not all(
            callable(getattr(store, name, None))
            for name in ("get", "put", "delete", "list", "append", "head", "read", "chains")
        ):
            raise LeashError("invalid_request", "Leash needs a store: Leash(store)")
        if not is_number(approval_ttl_seconds) or approval_ttl_seconds <= 0:
            raise LeashError("invalid_request", "approval_ttl_seconds must be a number above zero")
        if not is_number(max_stored_input_bytes):
            raise LeashError("invalid_request", "max_stored_input_bytes must be a number")
        if not is_number(approval_poll_ms):
            raise LeashError("invalid_request", "approval_poll_ms must be a number")
        clock = now if now is not None else (lambda: datetime.datetime.now(datetime.timezone.utc))
        report = on_error if on_error is not None else _report
        #: Read, export and check the record.
        self.record = RecordLog(
            store=store, now=clock, on_error=report, key=read_key(record_key), make_id=ids, on_record=on_record
        )
        self._actions: dict[str, _Action] = {}
        self._ctx = Context(
            store=store,
            log=self.record,
            now=lambda: iso_time(clock()),
            new_id=ids if ids is not None else new_id,
            on_error=report,
            known_actions=lambda: set(self._actions) if self._actions else None,
            approval_ttl_seconds=approval_ttl_seconds,
            approval_poll_ms=max(10, approval_poll_ms),
            notify=notify,
        )
        self._max_stored_input_bytes = max(0, max_stored_input_bytes)
        #: List approval requests, and say yes or no to them.
        self.approvals = Approvals(self._ctx)
        #: Create, change, pause and revoke grants.
        self.grants = Grants(self._ctx, self.approvals)

    def define_action(
        self,
        name: str,
        *,
        title: Optional[str] = None,
        args: Optional[Callable[[Any, Principal], Any]] = None,
        describe: Optional[Callable[[Any, dict[str, Any]], Any]] = None,
        redact: Optional[Callable[[Any], Any]] = None,
    ) -> "Leash":
        """Tells the kit about one of the product's actions.

        Optional, and worth doing: once any action is defined, a grant whose
        rules can match none of the defined actions is refused as a likely
        typing mistake.

        ``title``: a name for people.

        ``args(input, principal)``: what the rules may look at. Left out, the
        rules see the call's input. Use it to add facts the rules need and the
        input does not carry, such as the amount of the invoice being paid.
        Must return a dict.

        ``describe(input, args)``: the call in words, for the person who is
        asked to approve it. If this function fails, the request goes out
        without the words.

        ``redact(input)``: returns the input as the kit should keep it, in the
        record and in approval requests, with anything that must not be kept
        taken out. It is handed the input as JSON. The fingerprint still
        covers the real input. What ``args`` returns is kept as it is, so
        leave secrets out of it.

        The three functions may be async when the call comes in through
        ``authorize_async`` or ``run_async``.
        """
        self._actions[check_action_name(name)] = _Action(title=title, args=args, describe=describe, redact=redact)
        return self

    @property
    def actions(self) -> list[str]:
        """The names of the actions the product has defined."""
        return list(self._actions)

    # ------------------------------------------------------------ the guard

    def authorize(
        self, principal: Any, action: str, input: Any = None, *, wait_for_approval_ms: float = 0  # noqa: A002
    ) -> Decision:
        """Decides whether an agent may carry out an action now.

        - ``Allowed``: go ahead, then call exactly one of ``complete()``,
          ``fail(error)`` or ``release()`` on the answer, so the record shows
          how it ended.
        - ``Denied``: do not carry it out. ``message`` says why.
        - ``Pending``: do not carry it out. A person has been asked; when they
          approve, the same call will be allowed, once.

        ``input``: the arguments of the call. Anything JSON can hold.

        ``wait_for_approval_ms``: how long to wait for a person when the call
        needs approval. 0 (the default) answers ``Pending`` at once. The wait
        holds the calling thread; in async code use ``authorize_async``.

        Raises when the check itself could not be completed (the store is
        down, for example). Treat that as "not allowed".
        """
        who = check_principal(principal)
        name = check_action_name(action)
        deadline = time.monotonic() + self._wait(wait_for_approval_ms) / 1000
        try:
            call = _drive(self._read_call(name, who, input))
        except Exception as error:
            return self._unreadable(who, name, error)
        return self._decide(who, name, call, deadline)

    async def authorize_async(
        self, principal: Any, action: str, input: Any = None, *, wait_for_approval_ms: float = 0  # noqa: A002
    ) -> Decision:
        """``authorize`` for async code.

        The kit's work on the store is done in a worker thread, so the event
        loop is never held up by the database. Reading the call's arguments
        (turning them into JSON and fingerprinting them) is done on the loop,
        and takes time in proportion to their size. Waiting for approval does
        not hold a thread: the request is looked at again every
        ``approval_poll_ms``. If the caller is cancelled after the call was
        let through, what the call used is given back.
        """
        who = check_principal(principal)
        name = check_action_name(action)
        deadline = time.monotonic() + self._wait(wait_for_approval_ms) / 1000
        try:
            call = await _drive_async(self._read_call(name, who, input))
        except Exception as error:
            failure = error
            return await _aio.in_thread(lambda: self._unreadable(who, name, failure))
        return await self._decide_async(who, name, call, deadline)

    def run(
        self,
        principal: Any,
        action: str,
        input: Any,  # noqa: A002
        handler: Callable[[], Any],
        *,
        outcome: Optional[Callable[[Any], Any]] = None,
        wait_for_approval_ms: float = 0,
    ) -> Union[Done[Any], Denied, Pending]:
        """Checks an action and, if it is allowed, runs the handler and records how it ended.

        This is the call to build on.

        The handler is called without arguments, and only when the answer is
        ``Allowed``. If it raises, the failure is recorded and the error is
        raised on to you. Otherwise the result is ``Done`` with what the
        handler returned.

        ``outcome(value)`` reads the handler's return value. ``"completed"``
        is the default. Answer ``"incomplete"`` when the handler did not carry
        the action out (the call's share of the limits and its approval are
        given back), or ``{"failed": "why"}`` when it tried and failed.
        """
        if inspect.iscoroutinefunction(handler):
            raise TypeError("the handler is async: use run_async")
        decision = self.authorize(principal, action, input, wait_for_approval_ms=wait_for_approval_ms)
        if not isinstance(decision, Allowed):
            return decision
        try:
            value = handler()
        except BaseException as error:
            failure = error
            self._quietly(lambda: decision.fail(failure), "recording a failed action")
            raise
        if inspect.isawaitable(value):
            # The handler handed back work that has not run, and nothing here can run it.
            _close(value)
            self._quietly(decision.release, "recording a released action")
            raise TypeError("the handler is async: use run_async")
        self._settle(decision, self._read_outcome(outcome, value))
        return Done(value=value, decision=decision)

    async def run_async(
        self,
        principal: Any,
        action: str,
        input: Any,  # noqa: A002
        handler: Callable[[], Any],
        *,
        outcome: Optional[Callable[[Any], Any]] = None,
        wait_for_approval_ms: float = 0,
    ) -> Union[Done[Any], Denied, Pending]:
        """``run`` for async code. The handler may be async.

        If the caller is cancelled while the handler runs, that is recorded
        as a failed action: whether the action took effect is then not known.
        """
        decision = await self.authorize_async(principal, action, input, wait_for_approval_ms=wait_for_approval_ms)
        if not isinstance(decision, Allowed):
            return decision
        try:
            value = handler()
            if inspect.isawaitable(value):
                value = await value
        except BaseException as error:
            failure: Any = error
            if _aio.is_cancellation(error):
                failure = "the call was cancelled while the action was being carried out"
            await _aio.in_thread(
                lambda: self._quietly(lambda: decision.fail(failure), "recording a failed action")
            )
            raise
        result = self._read_outcome(outcome, value)
        await _aio.in_thread(lambda: self._settle(decision, result))
        return Done(value=value, decision=decision)

    def report_error(self, error: BaseException, context: str) -> None:
        """Hands a problem to the ``on_error`` function. For code that builds on the kit."""
        self._ctx.on_error(error, context)

    # ------------------------------------------------------------ internals

    @staticmethod
    def _wait(value: Any) -> float:
        if not is_number(value) or value < 0:
            raise LeashError(
                "invalid_request", "wait_for_approval_ms must be a number of milliseconds, zero or more"
            )
        return float(value)

    def _quietly(self, work: Callable[[], Any], context: str) -> None:
        try:
            work()
        except Exception as error:
            self._ctx.on_error(error, context)

    def _give_back(self, decision: Any) -> None:
        """For a call that was let through and whose caller has gone away meanwhile."""
        if isinstance(decision, Allowed):
            self._quietly(decision.release, "recording a released action")

    def _read_outcome(self, outcome: Optional[Callable[[Any], Any]], value: Any) -> Any:
        result: Any = "completed"
        if outcome is not None:
            try:
                result = outcome(value)
            except Exception as error:
                self._ctx.on_error(error, "outcome")
        return result

    def _settle(self, decision: Allowed, result: Any) -> None:
        # The action has happened. A problem with writing down how it ended must not lose its result.
        if result == "incomplete":
            self._quietly(decision.release, "recording a released action")
        elif result == "completed":
            self._quietly(decision.complete, "recording a completed action")
        else:
            # A reason is text, or an error. Anything else says nothing, and is not written down as if it did.
            said = result.get("failed") if isinstance(result, Mapping) else None
            why = said if (isinstance(said, str) and said != "") or isinstance(said, BaseException) else "the action failed"
            self._quietly(lambda: decision.fail(why), "recording a failed action")

    def _deny(
        self,
        chain: str,
        entry: dict[str, Any],
        action: str,
        code: str,
        message: str,
        grant_id: Optional[str] = None,
        rule: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> Denied:
        self.record.append(
            chain,
            {
                "type": "action.denied",
                **entry,
                "grant": grant_id,
                "reason": compact({"code": code, "message": message, "rule": rule, "limit": limit}),
            },
        )
        return Denied(action=action, code=code, message=message, grant_id=grant_id, rule=rule, limit=limit)

    def _unreadable(self, who: Principal, action: str, error: Exception) -> Denied:
        """The answer to a call whose arguments could not be read."""
        if isinstance(error, LeashError) and error.code != "invalid_request":
            raise error
        # The agent is told only what the kit itself has to say. What went wrong inside the
        # product's own functions may hold what an agent must not see: that goes to the product.
        message = "The arguments of the call could not be read."
        if isinstance(error, _ProductError):
            self._ctx.on_error(error.failure, error.what)
            message = "The arguments of the call could not be read: %s." % error
        elif isinstance(error, (NotJson, LeashError)):
            message = "The arguments of the call could not be read: %s." % error_text(error)
        else:
            self._ctx.on_error(error, "reading the call")
        entry = compact({"agent": who.agent_id, "user": who.user_id, "tenant": who.tenant_id, "action": action})
        return self._deny(who.tenant_id or "", entry, action, "invalid_input", message)

    def _read_call(self, action: str, who: Principal, raw: Any) -> Generator[_Asked, Any, _Call]:
        """Reads a call's arguments.

        Written as a generator that asks for the product's functions to be
        called, so that the same steps serve plain and async callers.
        """
        definition = self._actions.get(action)
        # No input is the empty input: the same call in every language.
        input = to_json({} if raw is None else raw)  # noqa: A001
        has_args = definition is not None and definition.args is not None
        if definition is None or definition.args is None:
            args = input if isinstance(input, dict) else {}
        else:
            mapped = to_json((yield _Asked(definition.args, (raw, who), "args")))
            if not isinstance(mapped, dict):
                raise NotJson('the action\'s "args" function must return a JSON object')
            args = mapped
        digest = digest_of_json(action, input, args)
        # What the kit keeps of the input, in the record and in approval requests, is what `redact` leaves of it.
        # The function is handed a copy: whatever it does to it, the rules judge the call as it was sent.
        if definition is None or definition.redact is None:
            kept = self._bounded(input)
        else:
            kept = self._bounded(to_json((yield _Asked(definition.redact, (to_json(input),), "redact"))))
        kept_args = self._bounded(args) if has_args else None
        summary: Optional[str] = None
        if definition is not None and definition.describe is not None:
            try:
                text = yield _Asked(definition.describe, (raw, to_json(args)), "describe")
                if isinstance(text, str):
                    summary = well_formed(str.__str__(text))[:500]
            except Exception as error:
                # The summary only helps the person who decides. Without it they still see the action and its input.
                self._ctx.on_error(error.failure if isinstance(error, _ProductError) else error, "describe")
        entry = compact(
            {
                "agent": who.agent_id,
                "user": who.user_id,
                "tenant": who.tenant_id,
                "action": action,
                "inputDigest": digest,
                "args": kept_args,
            }
        )
        # The input may be the JSON value null, which is kept.
        entry["input"] = kept
        return _Call(
            input=input, args=args, digest=digest, entry=entry, kept_input=kept, kept_args=kept_args, summary=summary
        )

    def _bounded(self, value: Any) -> Any:
        """The value itself, or a short note in its place when it is too large to keep."""
        size = len(canonicalize(value).encode("utf-8"))
        return value if size <= self._max_stored_input_bytes else {"_omitted": "too large to keep", "bytes": size}

    def _decide(self, who: Principal, action: str, call: _Call, deadline: float) -> Decision:
        """Steps 2 to 7, waiting for a person in the calling thread."""
        steps = self._decide_steps(who, action, call, deadline)
        try:
            while True:
                approval_id, seconds = next(steps)
                self.approvals._pause(approval_id, seconds)
        except StopIteration as done:
            decision: Decision = done.value
            return decision
        finally:
            steps.close()

    async def _decide_async(self, who: Principal, action: str, call: _Call, deadline: float) -> Decision:
        """Steps 2 to 7 for async callers.

        The same steps as ``_decide``, so the answer is the same. The work on
        the store is done in worker threads; the waiting is done here, where
        it holds no thread and ends when the caller is cancelled.
        """
        steps = self._decide_steps(who, action, call, deadline)

        def advance() -> Any:
            try:
                return next(steps)
            except StopIteration as done:
                return _Decided(done.value)

        def give_back(step: Any) -> None:
            if isinstance(step, _Decided):
                self._give_back(step.decision)

        try:
            while True:
                step = await _aio.in_thread(advance, give_back)
                if isinstance(step, _Decided):
                    return step.decision
                await _aio.sleep(step[1])
        finally:
            # in_thread waits for work it started, so the steps are not running when a caller is
            # cancelled. They can be only when the coroutine itself was thrown away while a worker
            # had them (its event loop was closed under it): then nobody is left to answer.
            try:
                steps.close()
            except ValueError:
                pass

    def _decide_steps(
        self, who: Principal, action: str, call: _Call, deadline: float
    ) -> Generator[tuple[str, float], None, Decision]:
        """Steps 2 to 7. ``deadline`` is until when to wait for a person.

        Written as a generator, so that the same steps serve plain and async
        callers: each time there is a person to wait for, it hands out the
        request's id and the seconds to wait, and goes on when it is resumed.
        """
        chain = who.tenant_id or ""

        def deny(code: str, message: str, grant_id: Optional[str], rule: Optional[int] = None, limit: Optional[int] = None) -> Denied:
            return self._deny(chain, call.entry, action, code, message, grant_id, rule, limit)

        # The steps start again when something they rest on changed under them:
        # an approval was spent by another call, or time passed while waiting for a
        # person. Each round reads the grant anew, so a grant that was paused or
        # revoked in the meantime stops the call.
        for _ in range(RETRIES):
            # 2. The grant.
            grant = self.grants._find(who)
            now = self._ctx.now()
            refusal = _grant_refusal(grant, who.agent_id, who.user_id, now)
            if grant is None or refusal is not None:
                assert refusal is not None
                return deny(refusal[0], refusal[1], None if grant is None else grant["id"])
            grant_id: str = grant["id"]

            # 3. The rules.
            verdict = evaluate_rules(grant["rules"], action, call.args)
            if verdict.effect == "deny":
                return deny(
                    "not_allowed" if verdict.rule is None else "rule_denied", verdict.message, grant_id, verdict.rule
                )
            rule = verdict.rule
            assert rule is not None

            # 4. The limits.
            plan = plan_charges(grant["limits"], action, call.args, now)
            if isinstance(plan, Unmeasurable):
                return deny("invalid_input", plan.message, grant_id, None, plan.limit)
            charges: list[Charge] = plan

            def over_limit(charge: Charge, used: int, limits: list[dict[str, Any]] = grant["limits"], grant_id: str = grant_id) -> Denied:
                return deny(
                    "limit_exceeded", limit_message(limits[charge.limit - 1], charge, used), grant_id, None, charge.limit
                )

            # 5. A person's approval, if the rules ask for it.
            approved: Optional[ApprovalState] = None
            if verdict.effect == "approve":
                # No point asking a person about a call the limits would stop anyway.
                exceeded = first_exceeded(self._counters(grant_id), charges)
                if exceeded is not None:
                    return over_limit(*exceeded)
                state = yield from self.approvals._for_call(
                    CallForApproval(
                        grant=grant,
                        action=action,
                        input=call.kept_input,
                        args=call.kept_args,
                        digest=call.digest,
                        rule=rule,
                        reason=verdict.message,
                        summary=call.summary,
                        entry=call.entry,
                    ),
                    max(0.0, deadline - time.monotonic()) * 1000,
                )
                # The grant was revoked meanwhile, or time passed while waiting: look at the grant again.
                if state.status == "cancelled" or (state.status == "approved" and state.waited):
                    continue
                assert state.approval is not None
                if state.status == "pending":
                    request = Approval._from_wire(state.approval)
                    return Pending(
                        action=action,
                        message="%s Request %s is waiting for a decision until %s."
                        % (verdict.message, request.id, request.expires_at),
                        approval=request,
                    )
                if state.status == "rejected":
                    decided_by = state.approval.get("decidedBy")
                    note = state.approval.get("note")
                    return deny(
                        "approval_rejected",
                        "%s rejected this call (request %s)."
                        % ("A person" if decided_by is None else decided_by, state.approval["id"])
                        + ("" if note is None else " Note: %s" % note),
                        grant_id,
                        rule,
                    )
                approved = state

            # 6. Take the call's share of the limits, then spend the approval.
            exceeded = self._reserve(grant, charges)
            if exceeded is not None:
                return over_limit(*exceeded)
            if approved is not None and not self.approvals._use(approved):
                # Someone else spent or changed the approval in the meantime. Give the share back and look again.
                self._release(grant_id, charges)
                continue
            return self._let_through(who, action, call, chain, grant_id, rule, charges, approved)
        raise LeashError(
            "conflict", "The grant or the approval for this call kept changing. Nothing was carried out."
        )

    def _let_through(
        self,
        who: Principal,
        action: str,
        call: _Call,
        chain: str,
        grant_id: str,
        rule: int,
        charges: list[Charge],
        approved: Optional[ApprovalState],
    ) -> Allowed:
        """Step 7: write it down. No record, no action."""

        def undo() -> None:
            try:
                self._release(grant_id, charges)
                if approved is not None:
                    self.approvals._restore(approved)
            except Exception as error:
                self._ctx.on_error(error, "giving back what a call used")

        approval = None if approved is None else approved.approval
        follow_up = compact(
            {
                "agent": who.agent_id,
                "user": who.user_id,
                "tenant": who.tenant_id,
                "grant": grant_id,
                "action": action,
                "inputDigest": call.digest,
            }
        )
        try:
            entry = self.record.append(
                chain,
                {
                    "type": "action.allowed",
                    **call.entry,
                    "grant": grant_id,
                    "rule": rule,
                    "approval": None if approval is None else approval["id"],
                    "approvedBy": None if approval is None else approval.get("decidedBy"),
                },
            )
        except BaseException:
            undo()
            raise
        entry_id: str = entry["id"]
        once = _Once()

        def complete() -> None:
            if once.first():
                self.record.append(chain, {"type": "action.completed", **follow_up, "ref": entry_id})

        def fail(error: Any) -> None:
            if once.first():
                self.record.append(
                    chain, {"type": "action.failed", **follow_up, "ref": entry_id, "error": error_text(error)}
                )

        def release() -> None:
            if once.first():
                undo()
                self.record.append(chain, {"type": "action.released", **follow_up, "ref": entry_id})

        return Allowed(
            action=action,
            principal=who,
            grant_id=grant_id,
            rule=rule,
            entry_id=entry_id,
            approval_id=None if approval is None else approval["id"],
            _complete=complete,
            _fail=fail,
            _release=release,
        )

    def _counters(self, grant_id: str) -> Any:
        item = self._ctx.store.get(keys.usage(grant_id))
        return read_counters(None if item is None else item.value)

    def _reserve(self, grant: dict[str, Any], charges: list[Charge]) -> Optional[tuple[Charge, int]]:
        """Adds the charges to the grant's totals, all or none.

        Returns the limit that is in the way, if one is.
        """
        if not charges:
            return None
        key = keys.usage(grant["id"])
        live = {limit_id(limit) for limit in grant["limits"]}
        for _ in range(RETRIES * 5):
            item = self._ctx.store.get(key)
            counters = read_counters(None if item is None else item.value)
            exceeded = first_exceeded(counters, charges)
            if exceeded is not None:
                return exceeded
            following = {"v": 1, "counters": add_charges(counters, charges, live)}
            if self._ctx.store.put(key, following, 0 if item is None else item.version):
                return None
        raise LeashError("conflict", "The usage of the grant kept changing. Nothing was carried out.")

    def _release(self, grant_id: str, charges: list[Charge]) -> None:
        """Takes the charges back off the grant's totals."""
        if not charges:
            return
        key = keys.usage(grant_id)
        for _ in range(RETRIES * 5):
            item = self._ctx.store.get(key)
            if item is None:
                return
            following = {"v": 1, "counters": subtract_charges(read_counters(item.value), charges)}
            if self._ctx.store.put(key, following, item.version):
                return
        raise LeashError("conflict", "The usage of the grant kept changing while a call gave its share back.")
