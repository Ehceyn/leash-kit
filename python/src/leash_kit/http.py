"""For products that let agents in through an ordinary HTTP API."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional, Union

from .types import Approval, Denied, Pending
from .util import compact

__all__ = ["HttpAnswer", "http_answer_for"]


@dataclass(frozen=True)
class HttpAnswer:
    status: int
    headers: dict[str, str]
    #: The body, to be sent as JSON.
    body: dict[str, Any]


def http_answer_for(
    decision: Union[Denied, Pending], *, approval_url: Optional[Callable[[Approval], str]] = None
) -> HttpAnswer:
    """The response to send when a call was refused or is waiting for approval.

    - Refused: ``403`` with ``{"error": "action_denied", "code", "message"}``.
    - Waiting for approval: ``202`` with ``{"status": "pending_approval",
      "approvalId", "expiresAt", "message"}`` and a ``Retry-After`` header.
      Nothing has been done; the agent sends the same request again after a
      person approves.

    The body is the same JSON the TypeScript library sends, so an agent sees
    one format whatever the product is written in. It is plain data, so it
    fits any web framework.

    ``approval_url``: the address where a person can decide the request.
    """
    if isinstance(decision, Denied):
        return HttpAnswer(
            status=403,
            headers={"content-type": "application/json"},
            body=compact(
                {
                    "error": "action_denied",
                    "code": decision.code,
                    "message": decision.message,
                    "rule": decision.rule,
                    "limit": decision.limit,
                }
            ),
        )
    if not isinstance(decision, Pending):
        raise TypeError("http_answer_for takes a call that was refused or is waiting for approval")
    return HttpAnswer(
        status=202,
        headers={"content-type": "application/json", "retry-after": "30"},
        body=compact(
            {
                "status": "pending_approval",
                "approvalId": decision.approval.id,
                "expiresAt": decision.approval.expires_at,
                "message": decision.message,
                "approvalUrl": None if approval_url is None else approval_url(decision.approval),
            }
        ),
    )
