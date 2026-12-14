"""What the kit hands back: grants, approval requests and the answers of the guard.

Each of them has ``to_dict()``, which gives the same JSON the TypeScript
library gives, with the same names (``agentId``, ``expiresAt``). That is the
form in which they are stored, and the form to send to a browser.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Generic, Optional, TypeVar, Union

from .errors import LeashError
from .util import check_id, compact

__all__ = [
    "Allowed",
    "Approval",
    "Decision",
    "Denied",
    "Done",
    "Grant",
    "LimitUsage",
    "Pending",
    "Principal",
]

T = TypeVar("T")


@dataclass(frozen=True)
class Principal:
    """Who is calling: an agent, the person it acts for, and that person's account."""

    #: The agent. With OAuth this is the client id of the agent's application.
    agent_id: str
    #: The person the agent acts for. With OAuth this is the token's subject.
    user_id: str
    #: The customer account (organisation, workspace) the person belongs to, if the product has them.
    tenant_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return compact({"agentId": self.agent_id, "userId": self.user_id, "tenantId": self.tenant_id})


def check_principal(value: Any) -> Principal:
    """Checks a principal that came from outside. Internal."""
    if isinstance(value, Principal):
        agent_id, user_id, tenant_id = value.agent_id, value.user_id, value.tenant_id
    elif isinstance(value, Mapping):
        agent_id, user_id, tenant_id = value.get("agent_id"), value.get("user_id"), value.get("tenant_id")
    else:
        raise LeashError("invalid_request", "principal must be a Principal with agent_id and user_id")
    return Principal(
        check_id(agent_id, "agent_id"),
        check_id(user_id, "user_id"),
        None if tenant_id is None else check_id(tenant_id, "tenant_id"),
    )


@dataclass(frozen=True)
class Grant:
    """A customer's permission for one agent to act for one person, with limits."""

    id: str
    agent_id: str
    user_id: str
    #: The rules, as stored: ``{"action": [...], "effect": ..., "when": [...], "note": ...}``.
    rules: list[dict[str, Any]]
    #: The limits, as stored: ``{"action": [...], "max": ..., "per": ..., "sum": ..., "note": ...}``.
    limits: list[dict[str, Any]]
    #: ``active``, ``suspended`` or ``revoked``.
    status: str
    created_at: str
    created_by: str
    updated_at: str
    tenant_id: Optional[str] = None
    #: A name for people, such as "Bookkeeping assistant".
    label: Optional[str] = None
    #: When the grant stops working by itself.
    expires_at: Optional[str] = None
    #: Who last suspended, resumed or revoked the grant, when, and why.
    status_by: Optional[str] = None
    status_at: Optional[str] = None
    status_reason: Optional[str] = None

    @property
    def principal(self) -> Principal:
        """The agent and the person this grant is for."""
        return Principal(self.agent_id, self.user_id, self.tenant_id)

    def to_dict(self) -> dict[str, Any]:
        return compact(
            {
                "v": 1,
                "id": self.id,
                "agentId": self.agent_id,
                "userId": self.user_id,
                "tenantId": self.tenant_id,
                "label": self.label,
                "rules": copy.deepcopy(self.rules),
                "limits": copy.deepcopy(self.limits),
                "status": self.status,
                "expiresAt": self.expires_at,
                "createdAt": self.created_at,
                "createdBy": self.created_by,
                "updatedAt": self.updated_at,
                "statusBy": self.status_by,
                "statusAt": self.status_at,
                "statusReason": self.status_reason,
            }
        )

    @classmethod
    def _from_wire(cls, data: Mapping[str, Any]) -> "Grant":
        return cls(
            id=data["id"],
            agent_id=data["agentId"],
            user_id=data["userId"],
            tenant_id=data.get("tenantId"),
            label=data.get("label"),
            rules=copy.deepcopy(data["rules"]),
            limits=copy.deepcopy(data["limits"]),
            status=data["status"],
            expires_at=data.get("expiresAt"),
            created_at=data.get("createdAt", ""),
            created_by=data.get("createdBy", ""),
            updated_at=data.get("updatedAt", ""),
            status_by=data.get("statusBy"),
            status_at=data.get("statusAt"),
            status_reason=data.get("statusReason"),
        )


@dataclass(frozen=True)
class LimitUsage:
    """How much of one limit has been used in the current period."""

    #: The position of the limit in the grant, counting from 1.
    limit: int
    #: The limit in words, such as "at most 100 actions per day (UTC)".
    description: str
    #: The current period, such as ``2026-12-11`` for a daily limit.
    window: str
    used: Union[int, float]
    max: Union[int, float]
    remaining: Union[int, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "limit": self.limit,
            "description": self.description,
            "window": self.window,
            "used": self.used,
            "max": self.max,
            "remaining": self.remaining,
        }


@dataclass(frozen=True)
class Approval:
    """A request for a person to approve one specific call."""

    id: str
    grant_id: str
    agent_id: str
    user_id: str
    action: str
    #: The call's input, as the agent sent it, less what the action's ``redact`` took out.
    input: Any
    #: A fingerprint of the action, the input and what the rules saw. The approval is good for this call only.
    input_digest: str
    #: The position, counting from 1, of the rule that asked for approval.
    rule: int
    #: Why approval is needed, in words.
    reason: str
    #: ``pending``, ``approved``, ``rejected``, ``cancelled``, ``expired`` or ``used``.
    status: str
    requested_at: str
    expires_at: str
    tenant_id: Optional[str] = None
    #: What the rules saw, when the action has an ``args`` function.
    args: Optional[dict[str, Any]] = None
    #: The action in words, from the action's ``describe`` function.
    summary: Optional[str] = None
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None
    note: Optional[str] = None
    used_at: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data = compact(
            {
                "v": 1,
                "id": self.id,
                "grantId": self.grant_id,
                "agentId": self.agent_id,
                "userId": self.user_id,
                "tenantId": self.tenant_id,
                "action": self.action,
                "args": copy.deepcopy(self.args),
                "inputDigest": self.input_digest,
                "summary": self.summary,
                "rule": self.rule,
                "reason": self.reason,
                "status": self.status,
                "requestedAt": self.requested_at,
                "expiresAt": self.expires_at,
                "decidedAt": self.decided_at,
                "decidedBy": self.decided_by,
                "note": self.note,
                "usedAt": self.used_at,
            }
        )
        # The input may be the JSON value null, which is not the same as no input.
        data["input"] = copy.deepcopy(self.input)
        return data

    @classmethod
    def _from_wire(cls, data: Mapping[str, Any]) -> "Approval":
        return cls(
            id=data["id"],
            grant_id=data["grantId"],
            agent_id=data["agentId"],
            user_id=data.get("userId", ""),
            tenant_id=data.get("tenantId"),
            action=data.get("action", ""),
            input=copy.deepcopy(data.get("input")),
            args=copy.deepcopy(data.get("args")),
            input_digest=data["inputDigest"],
            summary=data.get("summary"),
            rule=data.get("rule", 0),
            reason=data.get("reason", ""),
            status=data["status"],
            requested_at=data.get("requestedAt", ""),
            expires_at=data["expiresAt"],
            decided_at=data.get("decidedAt"),
            decided_by=data.get("decidedBy"),
            note=data.get("note"),
            used_at=data.get("usedAt"),
        )


@dataclass(frozen=True, eq=False)
class Allowed:
    """The call may go ahead. Report how it ended with exactly one of ``complete``, ``fail`` or ``release``."""

    action: str
    principal: Principal
    grant_id: str
    #: The position, counting from 1, of the rule that let the call through.
    rule: int
    #: The id of the record entry that says the call was let through.
    entry_id: str
    #: The approval request that was used up for this call, if the rule asked for one.
    approval_id: Optional[str] = None
    status: str = field(default="allowed", init=False)
    _complete: Optional[Callable[[], None]] = field(default=None, repr=False)
    _fail: Optional[Callable[[Any], None]] = field(default=None, repr=False)
    _release: Optional[Callable[[], None]] = field(default=None, repr=False)

    def complete(self) -> None:
        """Records that the action was carried out."""
        if self._complete is not None:
            self._complete()

    def fail(self, error: Any) -> None:
        """Records that the action was attempted and failed. ``error`` is an exception, or text."""
        if self._fail is not None:
            self._fail(error)

    def release(self) -> None:
        """Records that the action was not carried out after all.

        Gives back what the call used: its share of the limits and its approval.
        """
        if self._release is not None:
            self._release()

    async def complete_async(self) -> None:
        """``complete`` for async code: the writing is done in a worker thread."""
        from ._aio import in_thread

        await in_thread(self.complete)

    async def fail_async(self, error: Any) -> None:
        """``fail`` for async code: the writing is done in a worker thread."""
        from ._aio import in_thread

        await in_thread(lambda: self.fail(error))

    async def release_async(self) -> None:
        """``release`` for async code: the writing is done in a worker thread."""
        from ._aio import in_thread

        await in_thread(self.release)

    def to_dict(self) -> dict[str, Any]:
        return compact(
            {
                "status": "allowed",
                "action": self.action,
                "principal": self.principal.to_dict(),
                "grantId": self.grant_id,
                "rule": self.rule,
                "approvalId": self.approval_id,
                "entryId": self.entry_id,
            }
        )


@dataclass(frozen=True)
class Denied:
    """The call was refused. Nothing was carried out."""

    action: str
    #: ``no_grant``, ``grant_revoked``, ``grant_suspended``, ``grant_expired``, ``rule_denied``,
    #: ``not_allowed``, ``limit_exceeded``, ``approval_rejected`` or ``invalid_input``.
    code: str
    #: The refusal in words. Safe to show to the agent.
    message: str
    grant_id: Optional[str] = None
    #: The position, counting from 1, of the rule that refused the call.
    rule: Optional[int] = None
    #: The position, counting from 1, of the limit that was reached.
    limit: Optional[int] = None
    status: str = field(default="denied", init=False)

    def to_dict(self) -> dict[str, Any]:
        return compact(
            {
                "status": "denied",
                "action": self.action,
                "code": self.code,
                "message": self.message,
                "grantId": self.grant_id,
                "rule": self.rule,
                "limit": self.limit,
            }
        )


@dataclass(frozen=True)
class Pending:
    """The call is waiting for a person. Nothing was carried out."""

    action: str
    message: str
    approval: Approval
    status: str = field(default="pending", init=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "pending",
            "action": self.action,
            "message": self.message,
            "approval": self.approval.to_dict(),
        }


#: What ``authorize`` answers.
Decision = Union[Allowed, Denied, Pending]


@dataclass(frozen=True, eq=False)
class Done(Generic[T]):
    """The action was allowed and the handler ran. ``value`` is what the handler returned."""

    value: T
    decision: Allowed
    status: str = field(default="done", init=False)
