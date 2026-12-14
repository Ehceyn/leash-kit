"""Grants: a customer's permission for one agent to act for one person, with rules and limits.

Creating, changing, pausing and revoking them.

An agent holds at most one live grant per person (and tenant). Revoking it is
the off switch: the agent's very next call is refused, and nothing about the
person's own account changes.
"""

from __future__ import annotations

from typing import Any, Optional

from ._context import RETRIES, Context, discard, load_grant, read_grant
from .approvals import Approvals
from .canonical import canonicalize, micros_to_number, to_micros
from .errors import LeashError
from .limits import describe_limit, limit_id, read_counters, used_in
from .policy import check_limits, check_rules
from .types import Grant, LimitUsage, check_principal
from .util import check_id, check_text, compact, keys, read_time, text_order, window_key

__all__ = ["Grants"]


class _Keep:
    """Stands for "leave this as it is" where ``None`` means "remove it"."""

    def __repr__(self) -> str:
        return "KEEP"


#: The default of every field of ``Grants.update``: the field stays as it is.
KEEP: Any = _Keep()


def _is_live(grant: dict[str, Any], now: str) -> bool:
    expires_at = grant.get("expiresAt")
    return grant["status"] != "revoked" and not (expires_at is not None and expires_at <= now)


def _snapshot(grant: dict[str, Any]) -> dict[str, Any]:
    """What a grant permits, for the record: enough to tell later what the agent was allowed at the time."""
    return compact(
        {
            "label": grant.get("label"),
            "rules": grant["rules"],
            "limits": grant["limits"],
            "expiresAt": grant.get("expiresAt"),
        }
    )


def _entry_for(grant: dict[str, Any]) -> dict[str, Any]:
    return compact(
        {"agent": grant["agentId"], "user": grant["userId"], "tenant": grant.get("tenantId"), "grant": grant["id"]}
    )


def _chain(grant: dict[str, Any]) -> str:
    tenant = grant.get("tenantId")
    return tenant if isinstance(tenant, str) else ""


class Grants:
    """Create, change, pause and revoke grants. Reached as ``leash.grants``."""

    def __init__(self, ctx: Context, approvals: Approvals) -> None:
        self._ctx = ctx
        self._approvals = approvals

    def create(
        self,
        *,
        agent_id: str,
        user_id: str,
        rules: Any,
        tenant_id: Optional[str] = None,
        label: Optional[str] = None,
        limits: Any = None,
        expires_at: Any = None,
        by: Optional[str] = None,
        allow_unknown_actions: bool = False,
    ) -> Grant:
        """Gives an agent a grant.

        ``rules``: a list such as ``[{"action": "invoices.read", "effect": "allow"}]``.
        ``limits``: a list such as ``[{"max": 100, "per": "day"}]``.
        ``expires_at``: when the grant stops working by itself. A ``datetime``
        with a time zone, or an ISO 8601 time with a time zone.
        ``by``: the person who gives the grant. Left out, it is the person the
        agent will act for.
        ``allow_unknown_actions``: accept rules that name actions the product
        has not defined.

        Fails with ``grant_exists`` if the agent already holds a live grant
        for this person: change that one, or revoke it first.
        """
        store, log = self._ctx.store, self._ctx.log
        principal = check_principal({"agent_id": agent_id, "user_id": user_id, "tenant_id": tenant_id})
        known = None if allow_unknown_actions else self._ctx.known_actions()
        checked_rules = check_rules(rules, known)
        checked_limits = check_limits(limits, known)
        label = check_text(label, "label", 200)
        by = principal.user_id if by is None else check_id(by, "by")
        now = self._ctx.now()
        expiry = self._expiry(expires_at, now)
        key = keys.grant(principal.agent_id, principal.user_id, principal.tenant_id)

        for _ in range(RETRIES):
            existing = store.get(key)
            old = None if existing is None else read_grant(existing.value)
            if old is not None and _is_live(old, now):
                raise LeashError(
                    "grant_exists",
                    'Agent "%s" already has a grant for user "%s" (%s). Change that grant, or revoke it first.'
                    % (principal.agent_id, principal.user_id, old["id"]),
                )
            grant = compact(
                {
                    "v": 1,
                    "id": self._ctx.new_id("gr_"),
                    "agentId": principal.agent_id,
                    "userId": principal.user_id,
                    "tenantId": principal.tenant_id,
                    "label": label,
                    "rules": checked_rules,
                    "limits": checked_limits,
                    "status": "active",
                    "expiresAt": expiry,
                    "createdAt": now,
                    "createdBy": by,
                    "updatedAt": now,
                }
            )
            id_key = keys.grant_id(grant["id"])
            if not store.put(id_key, {"key": key}, 0):
                continue
            if not store.put(key, grant, 0 if existing is None else existing.version):
                discard(store, id_key)
                continue
            try:
                log.append(
                    principal.tenant_id or "",
                    {"type": "grant.created", **_entry_for(grant), "by": by, "detail": _snapshot(grant)},
                )
            except BaseException:
                # A grant that is not on record must not exist.
                self._put_back(key, grant, old)
                discard(store, id_key)
                raise
            if old is not None:
                # The old grant is gone for good. Clear what belonged to it.
                try:
                    if old["status"] != "revoked":
                        self._approvals._cancel_for_grant(old, by)
                    discard(store, keys.grant_id(old["id"]))
                    discard(store, keys.usage(old["id"]))
                except Exception as error:
                    self._ctx.on_error(error, "clearing up after a replaced grant")
            return Grant._from_wire(grant)
        raise LeashError("conflict", "The grant kept changing while it was being created. Try again.")

    def get(self, id: str) -> Optional[Grant]:  # noqa: A002 - named as in the TypeScript library
        """The grant with this id, or ``None``."""
        found = load_grant(self._ctx.store, check_id(id, "id"))
        return None if found is None else Grant._from_wire(found[1])

    def find(self, principal: Any) -> Optional[Grant]:
        """The grant an agent holds for a person, in whatever state it is, or ``None``."""
        grant = self._find(check_principal(principal))
        return None if grant is None else Grant._from_wire(grant)

    def _find(self, principal: Any) -> Optional[dict[str, Any]]:
        item = self._ctx.store.get(keys.grant(principal.agent_id, principal.user_id, principal.tenant_id))
        return None if item is None else read_grant(item.value)

    def list(
        self,
        *,
        tenant_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[Grant]:
        """Grants, oldest first. Without a filter: all of them."""
        return [Grant._from_wire(grant) for grant in self._list(tenant_id, agent_id, user_id, status)]

    def _list(
        self, tenant_id: Optional[str], agent_id: Optional[str], user_id: Optional[str], status: Optional[str]
    ) -> list[dict[str, Any]]:
        prefix = keys.all_grants
        if tenant_id is not None:
            tenant = check_id(tenant_id, "tenant_id")
            prefix = keys.grants_of_tenant(tenant) if agent_id is None else keys.grants_of_agent(tenant, agent_id)
        grants = [
            grant
            for grant in (read_grant(item.value) for item in self._ctx.store.list(prefix))
            if (agent_id is None or grant["agentId"] == agent_id)
            and (user_id is None or grant["userId"] == user_id)
            and (status is None or grant["status"] == status)
        ]

        def order(grant: dict[str, Any]) -> tuple[bytes, bytes]:
            created = grant.get("createdAt")
            return (text_order(created if isinstance(created, str) else ""), text_order(grant["id"]))

        return sorted(grants, key=order)

    def update(
        self,
        id: str,  # noqa: A002
        *,
        by: str,
        rules: Any = KEEP,
        limits: Any = KEEP,
        label: Any = KEEP,
        expires_at: Any = KEEP,
        allow_unknown_actions: bool = False,
    ) -> Grant:
        """Changes a grant's rules, limits, label or expiry.

        A field that is not passed stays as it is. ``label=None`` and
        ``expires_at=None`` remove the label and the expiry; ``limits=None``
        removes every limit. What has been used of the limits so far is kept.
        ``by`` is the person who makes the change.
        """
        check_id(id, "id")
        by = check_id(by, "by")
        store, log = self._ctx.store, self._ctx.log
        known = None if allow_unknown_actions else self._ctx.known_actions()
        new_rules = None if rules is KEEP else check_rules(rules, known)
        new_limits = None if limits is KEEP else check_limits(limits, known)
        new_label = None if label is KEEP else check_text(label, "label", 200)

        for _ in range(RETRIES):
            found = load_grant(store, id)
            if found is None:
                raise LeashError("not_found", "There is no grant %s." % id)
            item, grant = found
            if grant["status"] == "revoked":
                raise LeashError(
                    "wrong_state", "Grant %s is revoked and cannot be changed. Create a new grant instead." % id
                )
            now = self._ctx.now()
            changed = dict(grant, updatedAt=now)
            if new_rules is not None:
                changed["rules"] = new_rules
            if new_limits is not None:
                changed["limits"] = new_limits
            if label is None:
                changed.pop("label", None)
            elif new_label is not None:
                changed["label"] = new_label
            if expires_at is None:
                changed.pop("expiresAt", None)
            elif expires_at is not KEEP:
                changed["expiresAt"] = self._expiry(expires_at, now)
            if not store.put(item.key, changed, item.version):
                continue
            try:
                log.append(
                    _chain(grant),
                    {"type": "grant.updated", **_entry_for(changed), "by": by, "detail": _snapshot(changed)},
                )
            except BaseException:
                # A change that is not on record must not count.
                self._put_back(item.key, changed, grant)
                raise
            return Grant._from_wire(changed)
        raise LeashError("conflict", "Grant %s kept changing while it was being updated. Try again." % id)

    def suspend(self, id: str, *, by: str, reason: Optional[str] = None) -> Grant:  # noqa: A002
        """Pauses a grant. Every call is refused until it is resumed."""
        return Grant._from_wire(self._set_status(id, "suspended", by, reason))

    def resume(self, id: str, *, by: str, reason: Optional[str] = None) -> Grant:  # noqa: A002
        """Lets a suspended grant work again."""
        return Grant._from_wire(self._set_status(id, "active", by, reason))

    def revoke(self, id: str, *, by: str, reason: Optional[str] = None) -> Grant:  # noqa: A002
        """The off switch.

        The agent's next call is refused, open approval requests are
        cancelled, and the grant cannot be brought back. The person's own
        account is not touched. A call that was already let through is not
        stopped.
        """
        return Grant._from_wire(self._set_status(id, "revoked", by, reason))

    def revoke_agent(
        self, agent_id: str, *, by: str, reason: Optional[str] = None, tenant_id: Optional[str] = None
    ) -> list[Grant]:
        """Revokes every grant an agent holds, in one tenant or in all of them.

        Returns the grants that were revoked.
        """
        check_id(agent_id, "agent_id")
        check_id(by, "by")
        revoked: list[Grant] = []
        for grant in self._list(tenant_id, agent_id, None, None):
            if grant["status"] != "revoked":
                revoked.append(Grant._from_wire(self._set_status(grant["id"], "revoked", by, reason)))
        return revoked

    def usage(self, id: str) -> list[LimitUsage]:  # noqa: A002
        """How much of each limit the grant has used in the current period."""
        found = load_grant(self._ctx.store, check_id(id, "id"))
        if found is None:
            raise LeashError("not_found", "There is no grant %s." % id)
        stored = self._ctx.store.get(keys.usage(id))
        counters = read_counters(None if stored is None else stored.value)
        now = self._ctx.now()
        result: list[LimitUsage] = []
        for index, limit in enumerate(found[1]["limits"]):
            window = window_key(limit["per"], now)
            used = used_in(counters, limit_id(limit), window)
            maximum = to_micros(limit["max"]) or 0
            result.append(
                LimitUsage(
                    limit=index + 1,
                    description=describe_limit(limit),
                    window=window,
                    used=micros_to_number(used),
                    max=limit["max"],
                    remaining=micros_to_number(maximum - used if maximum > used else 0),
                )
            )
        return result

    def _set_status(self, grant_id: str, to: str, by: Any, reason: Any) -> dict[str, Any]:
        check_id(grant_id, "id")
        by = check_id(by, "by")
        reason = check_text(reason, "reason", 500)
        store, log = self._ctx.store, self._ctx.log
        for _ in range(RETRIES):
            found = load_grant(store, grant_id)
            if found is None:
                raise LeashError("not_found", "There is no grant %s." % grant_id)
            item, grant = found
            if grant["status"] == to:
                return grant
            if grant["status"] == "revoked":
                raise LeashError(
                    "wrong_state",
                    "Grant %s is revoked. That cannot be undone; create a new grant instead." % grant_id,
                )
            now = self._ctx.now()
            rest = {name: value for name, value in grant.items() if name not in ("statusAt", "statusBy", "statusReason")}
            changed = compact(dict(rest, status=to, statusAt=now, statusBy=by, statusReason=reason, updatedAt=now))
            if not store.put(item.key, changed, item.version):
                continue

            kind = "grant.revoked" if to == "revoked" else "grant.suspended" if to == "suspended" else "grant.resumed"
            failure: Optional[BaseException] = None
            try:
                log.append(_chain(grant), {"type": kind, **_entry_for(changed), "by": by, "note": reason})
            except BaseException as error:
                failure = error
                # Stopping an agent must hold even if the record cannot be written. Starting it again must not.
                if to == "active":
                    self._put_back(item.key, changed, grant)
            if to == "revoked":
                try:
                    self._approvals._cancel_for_grant(changed, by)
                except BaseException as error:
                    if failure is None:
                        failure = error
            if failure is not None:
                raise failure
            return changed
        raise LeashError("conflict", "Grant %s kept changing. Try again." % grant_id)

    @staticmethod
    def _expiry(value: Any, now: str) -> Optional[str]:
        if value is None:
            return None
        expires_at = read_time(value, "expires_at")
        if expires_at <= now:
            raise LeashError("invalid_grant", "expires_at: must be in the future")
        return expires_at

    def _put_back(self, key: str, written: dict[str, Any], earlier: Optional[dict[str, Any]]) -> None:
        """Undoes a write that could not be recorded.

        Puts the earlier grant back, or removes the new one, as long as what
        is stored is still what was written.
        """
        try:
            mine = canonicalize(written)
            for _ in range(3):
                item = self._ctx.store.get(key)
                if item is None or canonicalize(item.value) != mine:
                    return
                if earlier is None:
                    done = self._ctx.store.delete(key, item.version)
                else:
                    done = self._ctx.store.put(key, earlier, item.version)
                if done:
                    return
        except Exception as error:
            self._ctx.on_error(error, "grant rollback")
