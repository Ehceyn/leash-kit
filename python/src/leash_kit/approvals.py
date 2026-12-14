"""Approval requests: a risky call waits here until a person says yes or no.

A request belongs to one exact call (the action, its input and what the rules
saw). An approval can be spent once, on that call only, and only until it
expires.
"""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any, Optional

from ._context import RETRIES, Context, discard, load_approval, load_grant, read_approval
from .errors import LeashError
from .store import StoredItem
from .types import Approval
from .util import add_seconds, check_id, check_text, compact, keys, text_order

__all__ = ["Approvals"]

_NOTE_MAX = 500


@dataclass
class CallForApproval:
    """A call that needs approval, as the guard hands it over."""

    grant: dict[str, Any]
    action: str
    input: Any
    args: Optional[dict[str, Any]]
    digest: str
    rule: int
    reason: str
    summary: Optional[str]
    #: What goes into record entries about this call: who, what, and the input as it may be recorded.
    entry: dict[str, Any]


@dataclass
class ApprovalState:
    """Where a call stands.

    ``pending`` and ``rejected`` carry the request. ``cancelled`` means the
    grant was revoked, and the request with it. ``approved`` carries what is
    needed to spend the approval; ``waited`` says whether time passed while
    waiting for the decision.
    """

    status: str
    approval: Optional[dict[str, Any]] = None
    key: str = ""
    version: int = 0
    waited: bool = False


def _oldest_first(found: list[tuple[StoredItem, dict[str, Any]]]) -> list[tuple[StoredItem, dict[str, Any]]]:
    """Oldest first. The store hands items over in any order; what is done with them must not depend on it."""

    def order(pair: tuple[StoredItem, dict[str, Any]]) -> tuple[bytes, bytes]:
        approval = pair[1]
        requested = approval.get("requestedAt")
        return (text_order(requested if isinstance(requested, str) else ""), text_order(approval["id"]))

    return sorted(found, key=order)


def _chain(data: dict[str, Any]) -> str:
    tenant = data.get("tenantId")
    return tenant if isinstance(tenant, str) else ""


class Approvals:
    """List approval requests, and say yes or no to them. Reached as ``leash.approvals``."""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self._waiters: dict[str, set[threading.Event]] = {}
        self._lock = threading.Lock()

    def get(self, id: str) -> Optional[Approval]:  # noqa: A002 - named as in the TypeScript library
        """The request with this id, or ``None``."""
        found = load_approval(self._ctx.store, check_id(id, "id"))
        if found is None:
            return None
        return Approval._from_wire(self._settle(found[0], found[1]))

    def list(
        self,
        *,
        tenant_id: Optional[str] = None,
        grant_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[Approval]:
        """Requests, oldest first. Without a filter: all of them.

        Listing also tidies up: requests that ran out of time are marked
        expired, and requests that expired long ago are removed. What happened
        to them stays in the record.
        """
        store = self._ctx.store
        prefix = keys.all_approvals
        if grant_id is not None:
            found = load_grant(store, check_id(grant_id, "grant_id"))
            if found is None:
                return []
            prefix = keys.approvals_of_grant(found[1].get("tenantId"), found[1]["id"])
        elif tenant_id is not None:
            prefix = keys.approvals_of_tenant(check_id(tenant_id, "tenant_id"))
        now = self._ctx.now()
        remove_before = add_seconds(now, -self._ctx.approval_ttl_seconds)
        result: list[Approval] = []
        stored = [(item, read_approval(item.value)) for item in store.list(prefix)]
        for item, before in _oldest_first(stored):
            approval = self._settle(item, before)
            if approval["expiresAt"] < remove_before:
                discard(store, item.key)
                discard(store, keys.approval_id(approval["id"]))
                continue
            if status is None or approval["status"] == status:
                result.append(Approval._from_wire(approval))
        return result

    def approve(self, id: str, *, by: str, note: Optional[str] = None) -> Approval:  # noqa: A002
        """Says yes to a request. The agent's next identical call is then carried out, once.

        ``by`` is the person who decides, and must not be the agent. ``note``
        is a sentence for the record.
        """
        return self._decide(id, "approved", by, note)

    def reject(self, id: str, *, by: str, note: Optional[str] = None) -> Approval:  # noqa: A002
        """Says no to a request. The agent's next identical call is refused."""
        return self._decide(id, "rejected", by, note)

    def _decide(self, approval_id: str, to: str, by: Any, note: Any) -> Approval:
        check_id(approval_id, "id")
        by = check_id(by, "by")
        note = check_text(note, "note", _NOTE_MAX)
        store, log = self._ctx.store, self._ctx.log
        for _ in range(RETRIES):
            found = load_approval(store, approval_id)
            if found is None:
                raise LeashError("not_found", "There is no approval request %s." % approval_id)
            item = found[0]
            approval = self._settle(item, found[1])
            if approval["status"] != "pending":
                raise LeashError(
                    "wrong_state",
                    "Request %s cannot be decided: it is already %s." % (approval_id, approval["status"]),
                )
            if by == approval["agentId"]:
                raise LeashError(
                    "invalid_request", 'An agent cannot decide its own request. "by" must name a person.'
                )
            if to == "approved":
                grant = load_grant(store, approval["grantId"])
                if grant is None or grant[1]["status"] == "revoked":
                    self._cancel(item, approval, by, "The grant was revoked.")
                    raise LeashError(
                        "wrong_state",
                        "Request %s cannot be approved: the grant it belongs to was revoked." % approval_id,
                    )
            decided = dict(approval, status=to, decidedAt=self._ctx.now(), decidedBy=by)
            if note is None:
                decided.pop("note", None)
            else:
                decided["note"] = note
            if not store.put(item.key, decided, item.version):
                continue
            try:
                log.append(
                    _chain(approval),
                    {
                        "type": "approval.approved" if to == "approved" else "approval.rejected",
                        **self._entry(approval),
                        "by": by,
                        "note": note,
                    },
                )
            except BaseException:
                # A yes that is not on record must not count. Put the request back as it was.
                if to == "approved":
                    self._replace(item.key, approval_id, "approved", approval)
                raise
            self._wake(approval_id)
            return Approval._from_wire(decided)
        raise LeashError(
            "conflict", "Request %s kept changing while it was being decided. Try again." % approval_id
        )

    def _settle(self, item: StoredItem, approval: dict[str, Any]) -> dict[str, Any]:
        """Marks a request as expired if its time has run out.

        Returns the request as it now is: the very same object when nothing changed.
        """
        if approval["status"] not in ("pending", "approved") or self._ctx.now() < approval["expiresAt"]:
            return approval
        expired = dict(approval, status="expired")
        if self._ctx.store.put(item.key, expired, item.version):
            self._ctx.log.append(_chain(approval), {"type": "approval.expired", **self._entry(approval)})
            self._wake(approval["id"])
            return expired
        # Someone else changed the request at the same moment. Answer with what is stored now.
        again = self._ctx.store.get(item.key)
        stored = None if again is None else read_approval(again.value)
        return stored if stored is not None and stored["id"] == approval["id"] else expired

    def _cancel(self, item: StoredItem, approval: dict[str, Any], by: Optional[str], note: str) -> bool:
        cancelled = dict(approval, status="cancelled")
        if not self._ctx.store.put(item.key, cancelled, item.version):
            return False
        self._ctx.log.append(
            _chain(approval), {"type": "approval.cancelled", **self._entry(approval), "by": by, "note": note}
        )
        self._wake(approval["id"])
        return True

    def _replace(self, key: str, approval_id: str, from_status: str, to: dict[str, Any]) -> None:
        """Puts a request back to an earlier state, if it is still the same request in the state we left it in."""
        try:
            for _ in range(3):
                item = self._ctx.store.get(key)
                if item is None:
                    return
                current = read_approval(item.value)
                if current["id"] != approval_id or current["status"] != from_status:
                    return
                if self._ctx.store.put(key, to, item.version):
                    return
        except Exception as error:
            self._ctx.on_error(error, "approval rollback")

    @staticmethod
    def _entry(approval: dict[str, Any]) -> dict[str, Any]:
        return compact(
            {
                "agent": approval.get("agentId"),
                "user": approval.get("userId"),
                "tenant": approval.get("tenantId"),
                "grant": approval.get("grantId"),
                "action": approval.get("action"),
                "inputDigest": approval.get("inputDigest"),
                "approval": approval.get("id"),
            }
        )

    # ------------------------------------------------ used by the guard

    def _for_call(self, call: CallForApproval, wait_ms: float) -> Generator[tuple[str, float], None, ApprovalState]:
        """Finds where a call stands: waiting, refused, or approved and ready to be spent.

        Makes a new request when there is none that still counts.

        Written as a generator, so that the same steps serve plain and async
        callers. Each time there is a person to wait for, it hands out the
        request's id and how many seconds to wait before looking again; the
        caller waits in its own way (``_pause`` in a thread) and goes on.
        """
        store, log = self._ctx.store, self._ctx.log
        grant = call.grant
        tenant_id = grant.get("tenantId")
        key = keys.approval(tenant_id, grant["id"], call.digest)
        deadline = time.monotonic() + max(0.0, wait_ms) / 1000
        waited = False
        conflicts = 0
        while True:
            if conflicts >= RETRIES:
                raise LeashError("conflict", "The approval request kept changing. Nothing was carried out.")
            item = store.get(key)
            current: Optional[dict[str, Any]] = None
            if item is not None:
                stored = read_approval(item.value)
                current = self._settle(item, stored)
                if current is not stored:
                    # The request had run out of time and was just marked so. Look again, to work from what is stored now.
                    conflicts += 1
                    continue
            # A cancelled request means the grant was revoked. Do not open a new one for a grant that is gone.
            if current is not None and current["status"] == "cancelled" and self._standing_grant(grant["id"]) is None:
                return ApprovalState("cancelled")
            now = self._ctx.now()
            spent = (
                current is None
                or current["status"] in ("used", "expired", "cancelled")
                or (current["status"] == "rejected" and now >= current["expiresAt"])
            )
            if current is not None and not spent and current["status"] == "rejected":
                return ApprovalState("rejected", approval=current)
            if current is not None and item is not None and not spent and current["status"] == "approved":
                return ApprovalState("approved", approval=current, key=key, version=item.version, waited=waited)
            if spent:
                approval = compact(
                    {
                        "v": 1,
                        "id": self._ctx.new_id("ap_"),
                        "grantId": grant["id"],
                        "agentId": grant["agentId"],
                        "userId": grant["userId"],
                        "tenantId": tenant_id,
                        "action": call.action,
                        "args": call.args,
                        "inputDigest": call.digest,
                        "summary": call.summary,
                        "rule": call.rule,
                        "reason": call.reason,
                        "status": "pending",
                        "requestedAt": now,
                        "expiresAt": add_seconds(now, self._ctx.approval_ttl_seconds),
                    }
                )
                # The input may be the JSON value null, which is kept.
                approval["input"] = call.input
                # The pointer from the id goes in first: a pointer to nothing is harmless, a request nobody can find is not.
                id_key = keys.approval_id(approval["id"])
                if not store.put(id_key, {"key": key}, 0):
                    conflicts += 1
                    continue
                if not store.put(key, approval, 0 if item is None else item.version):
                    # Someone else changed the request for this call first. Take ours back and look again.
                    discard(store, id_key)
                    conflicts += 1
                    continue
                if current is not None:
                    discard(store, keys.approval_id(current["id"]))
                try:
                    log.append(
                        _chain(grant),
                        {
                            "type": "approval.requested",
                            **call.entry,
                            "grant": grant["id"],
                            "approval": approval["id"],
                            "reason": {"code": "approval_required", "message": call.reason, "rule": call.rule},
                            "detail": compact({"summary": call.summary, "expiresAt": approval["expiresAt"]}),
                        },
                    )
                except BaseException:
                    # A request that is not on record must not exist.
                    discard(store, key)
                    discard(store, id_key)
                    raise
                # The grant may have been revoked while the request was being made, after the
                # revoking had already cancelled the requests it could see. Then this one goes too.
                if self._standing_grant(grant["id"]) is None:
                    mine = store.get(key)
                    if mine is not None:
                        latest = read_approval(mine.value)
                        if latest["id"] == approval["id"] and latest["status"] == "pending":
                            gone = load_grant(store, grant["id"])
                            by = None if gone is None else gone[1].get("statusBy")
                            self._cancel(mine, latest, by, "The grant was revoked.")
                    return ApprovalState("cancelled")
                if self._ctx.notify is not None:
                    try:
                        answer = self._ctx.notify(Approval._from_wire(approval))
                        if inspect.isawaitable(answer):
                            close = getattr(answer, "close", None)
                            if callable(close):
                                close()
                            raise TypeError(
                                "notify must be a plain function, not an async one: start the slow work and return"
                            )
                    except Exception as error:
                        self._ctx.on_error(error, "notify")
                current = approval

            # Waiting for a person.
            assert current is not None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ApprovalState("pending", approval=current)
            yield current["id"], min(remaining, self._ctx.approval_poll_ms / 1000)
            waited = True

    def _standing_grant(self, grant_id: str) -> Optional[dict[str, Any]]:
        """The grant with this id, unless it was revoked or replaced."""
        found = load_grant(self._ctx.store, grant_id)
        return None if found is None or found[1]["status"] == "revoked" else found[1]

    def _use(self, state: ApprovalState) -> bool:
        """Spends an approval. Answers ``False`` if it was spent, or changed, in the meantime."""
        assert state.approval is not None
        used = dict(state.approval, status="used", usedAt=self._ctx.now())
        return self._ctx.store.put(state.key, used, state.version)

    def _restore(self, state: ApprovalState) -> None:
        """Gives a spent approval back, because the call it was spent on was not carried out."""
        assert state.approval is not None
        self._replace(state.key, state.approval["id"], "used", state.approval)

    def _cancel_for_grant(self, grant: dict[str, Any], by: str) -> None:
        """Cancels every request of a grant that is still open. Called when the grant is revoked."""
        items = self._ctx.store.list(keys.approvals_of_grant(grant.get("tenantId"), grant["id"]))
        for item, approval in _oldest_first([(item, read_approval(item.value)) for item in items]):
            if approval["status"] in ("pending", "approved"):
                self._cancel(item, approval, by, "The grant was revoked.")

    def _pause(self, approval_id: str, seconds: float) -> None:
        event = threading.Event()
        with self._lock:
            self._waiters.setdefault(approval_id, set()).add(event)
        try:
            event.wait(max(0.001, seconds))
        finally:
            with self._lock:
                waiting = self._waiters.get(approval_id)
                if waiting is not None:
                    waiting.discard(event)
                    if not waiting:
                        del self._waiters[approval_id]

    def _wake(self, approval_id: str) -> None:
        with self._lock:
            waiting = list(self._waiters.get(approval_id, ()))
        for event in waiting:
            event.set()
