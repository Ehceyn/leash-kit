"""Working out who is calling from an access token that the product's login system has already checked.

The kit does not log anyone in and does not validate tokens. It reads the
claims of a token that was validated before the call reached it. This file is
the only place that knows about token formats; when the standards for agent
identity settle, this is the part to replace.

The claims it reads:

- ``sub``: the person (RFC 9068, RFC 7662).
- ``act.sub``: the party acting for that person, when the token was issued by
  token exchange for delegation (RFC 8693, section 4.1).
- ``client_id``, or ``azp``: the application the token was issued to.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from .errors import LeashError
from .types import Principal

__all__ = ["principal_from_claims"]


def _text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value != "" else None


def principal_from_claims(
    claims: Mapping[str, Any],
    *,
    tenant_claim: Optional[str] = None,
    agent_claim: Optional[str] = None,
    user_claim: Optional[str] = None,
) -> Principal:
    """Reads the caller from the claims of a validated access token.

    The person is ``sub``. The agent is ``act.sub`` when the token names an
    actor, and otherwise the client the token was issued to (``client_id``,
    or ``azp``).

    ``tenant_claim``: the claim that holds the customer account
    (organisation, workspace), such as ``org_id``. Left out, there are no
    tenants.
    ``agent_claim``: the claim that holds the agent's id, when your login
    system puts it somewhere other than the standard claims.
    ``user_claim``: the claim that holds the person's id, when it is not ``sub``.

    Raises ``LeashError`` (``identity``) when either is missing, or when the
    token was issued to an application acting for itself (``sub`` equal to
    the client), because then there is no person the agent acts for.
    """
    if not isinstance(claims, Mapping):
        raise LeashError("identity", "The caller could not be identified: there are no token claims.")
    user_name = "sub" if user_claim is None else user_claim
    user_id = _text(claims.get(user_name))
    if user_id is None:
        raise LeashError(
            "identity",
            'The caller could not be identified: the token has no "%s" claim naming the person.' % user_name,
        )
    agent_id: Optional[str] = None
    if agent_claim is not None:
        agent_id = _text(claims.get(agent_claim))
    else:
        actor = claims.get("act")
        if isinstance(actor, Mapping):
            agent_id = _text(actor.get("sub"))
        if agent_id is None:
            agent_id = _text(claims.get("client_id"))
        if agent_id is None:
            agent_id = _text(claims.get("azp"))
    if agent_id is None:
        if agent_claim is not None:
            raise LeashError(
                "identity",
                'The caller could not be identified: the token has no "%s" claim naming the agent.' % agent_claim,
            )
        raise LeashError(
            "identity",
            'The caller could not be identified: the token names no agent (no "act.sub", "client_id" or "azp" claim).',
        )
    if agent_id == user_id:
        raise LeashError(
            "identity",
            "The token was issued to an application acting for itself, not for a person. "
            "A grant is always for an agent acting for a person.",
        )
    tenant_id: Optional[str] = None
    if tenant_claim is not None:
        tenant_id = _text(claims.get(tenant_claim))
        if tenant_id is None:
            raise LeashError(
                "identity", 'The caller could not be identified: the token has no "%s" claim.' % tenant_claim
            )
    return Principal(agent_id=agent_id, user_id=user_id, tenant_id=tenant_id)
