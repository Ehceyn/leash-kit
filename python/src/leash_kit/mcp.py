"""For MCP servers: put a tool's function behind the guard.

Works with the official Python SDK, ``mcp`` version 2 (``MCPServer``)::

    from mcp.server.mcpserver import MCPServer
    from leash_kit.mcp import guard

    server = MCPServer("books")

    @server.tool()
    @guard(leash, "payments.create")
    async def pay_supplier(supplier: str, amount: float) -> str:
        ...

On every call the guard identifies the caller, asks the kit, and then either
runs your function or answers with an error result that tells the agent the
action was not carried out. How the action ended goes on record.

The SDK validates a call's arguments against the tool's schema before it calls
the function, so the rules see validated input.
"""

from __future__ import annotations

import functools
import inspect
import typing
from collections.abc import Callable, Mapping
from typing import Any, Optional, Union

try:
    from mcp.server.auth.middleware.auth_context import get_access_token
    from mcp.server.mcpserver import Context, Resolve
    from mcp.types import CallToolResult, InputRequiredResult, TextContent
except ImportError as error:  # pragma: no cover - only without the SDK
    raise ImportError(
        'leash_kit.mcp needs the MCP SDK, version 2: pip install "leash-kit[mcp]"'
    ) from error

from .errors import LeashError
from .identity import principal_from_claims
from .leash import Leash
from .policy import check_action_name
from .types import Approval, Denied, Done, Pending, Principal, check_principal
from .util import error_text

__all__ = ["guard", "principal_from_access_token", "tool_result_for"]


def principal_from_access_token(
    token: Any,
    *,
    tenant_claim: Optional[str] = None,
    agent_claim: Optional[str] = None,
    user_claim: Optional[str] = None,
) -> Principal:
    """Reads the caller from the SDK's ``AccessToken``.

    The agent is the client the token was issued to (``client_id``), the
    person is its ``subject``, and anything else (``act`` if the token names
    an actor, the claim that holds the tenant) is read from the ``claims``
    your token verifier stored.
    """
    if token is None:
        raise LeashError(
            "identity",
            "The caller could not be identified: the call carries no validated access token. "
            'Put the server behind bearer authentication, or pass "identify".',
        )
    stored = getattr(token, "claims", None)
    claims: dict[str, Any] = dict(stored) if isinstance(stored, Mapping) else {}
    subject = getattr(token, "subject", None)
    if isinstance(subject, str) and subject != "":
        claims["sub"] = subject
    client_id = getattr(token, "client_id", None)
    if isinstance(client_id, str) and client_id != "":
        claims["client_id"] = client_id
    return principal_from_claims(claims, tenant_claim=tenant_claim, agent_claim=agent_claim, user_claim=user_claim)


def _not_carried_out(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def tool_result_for(
    decision: Union[Denied, Pending], *, approval_url: Optional[Callable[[Approval], str]] = None
) -> CallToolResult:
    """The MCP tool result for a call that was refused or is waiting for approval.

    The text is written for the agent: it says plainly that nothing was done,
    and what to do next.
    """
    if isinstance(decision, Denied):
        return _not_carried_out("Refused. %s The action was not carried out." % decision.message)
    where = ""
    if approval_url is not None:
        where = " A person can decide it here: %s" % approval_url(decision.approval)
    return _not_carried_out(
        "Not carried out: this action needs a person's approval first. %s%s "
        "Once it is approved, call this tool again with exactly the same arguments." % (decision.message, where)
    )


def _tool_outcome(result: Any) -> Any:
    """How a tool's result should go on record."""
    # The tool asked the client for more input and will be called again: the action has not happened yet.
    if isinstance(result, InputRequiredResult):
        return "incomplete"
    if isinstance(result, CallToolResult) and result.is_error:
        first = result.content[0] if result.content else None
        text = getattr(first, "text", None)
        return {"failed": text if isinstance(text, str) and text != "" else "the tool reported an error"}
    return "completed"


def _resolved_parameters(tool: Callable[..., Any]) -> frozenset[str]:
    """The parameters the SDK fills in by itself (``Annotated[T, Resolve(...)]``), which the agent did not send."""
    try:
        hints = typing.get_type_hints(tool, include_extras=True)
    except Exception:  # noqa: BLE001 - annotations that cannot be read name no such parameter
        return frozenset()
    names = set()
    for name, hint in hints.items():
        if typing.get_origin(hint) is typing.Annotated and any(
            isinstance(extra, Resolve) for extra in typing.get_args(hint)[1:]
        ):
            names.add(name)
    return frozenset(names)


def guard(
    leash: Leash,
    action: str,
    *,
    identify: Optional[Callable[[dict[str, Any]], Any]] = None,
    input: Optional[Callable[[dict[str, Any]], Any]] = None,  # noqa: A002 - named as what it gives
    wait_for_approval_ms: float = 0,
    approval_url: Optional[Callable[[Approval], str]] = None,
    tenant_claim: Optional[str] = None,
    agent_claim: Optional[str] = None,
    user_claim: Optional[str] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Puts an MCP tool's function behind the guard. Use it as a decorator, under ``@server.tool()``.

    ``action``: the action's name in your grants, such as ``payments.create``.

    ``identify(call)``: works out who is calling, and returns a
    ``Principal``. ``call`` is a dict of everything the tool was called with,
    by parameter name (including the SDK's ``Context``, when the tool takes
    it). Left out, the caller is read from the access token the SDK
    validated: the agent from its client id, the person from its subject.

    ``input(call)``: what the kit should treat as the call's input. Left out,
    it is the arguments the agent sent: everything the tool was called with
    except the ``Context`` and parameters the SDK fills in itself
    (``Resolve``).

    ``wait_for_approval_ms``: how long a call that needs approval waits for a
    person before answering "pending". Default 0.

    ``approval_url(approval)``: the address where a person can decide a
    request. It is passed on to the agent, to show to its user.

    ``tenant_claim``, ``agent_claim``, ``user_claim``: as in
    ``principal_from_claims``.
    """
    if not isinstance(leash, Leash):
        raise TypeError("guard takes the Leash first: guard(leash, 'payments.create')")
    # A name that could never be in a grant is a mistake in the code, and is said so at once.
    check_action_name(action)

    def decorate(tool: Callable[..., Any]) -> Callable[..., Any]:
        if not callable(tool):
            raise TypeError("guard(...) decorates a tool's function")
        signature = inspect.signature(tool)
        resolved = _resolved_parameters(tool)

        def read_call(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            return dict(signature.bind(*args, **kwargs).arguments)

        def who_is(found: Any) -> Principal:
            if found is None or inspect.isawaitable(found):
                close = getattr(found, "close", None)
                if callable(close):
                    close()
                raise TypeError('"identify" must return a Principal')
            return check_principal(found)

        def from_token() -> Principal:
            return principal_from_access_token(
                get_access_token(), tenant_claim=tenant_claim, agent_claim=agent_claim, user_claim=user_claim
            )

        def unidentified(error: Exception) -> CallToolResult:
            # What the kit says about a caller it cannot identify is safe to pass on. Anything else may not be.
            leash.report_error(error, 'identifying the caller of "%s"' % action)
            said = isinstance(error, LeashError) and error.code == "identity"
            why = error_text(error) if said else "The caller could not be identified."
            return _not_carried_out("Refused. %s The action was not carried out." % why)

        def unchecked(error: Exception) -> CallToolResult:
            leash.report_error(error, 'checking "%s"' % action)
            return _not_carried_out(
                "Refused. The permission check could not be completed, so the action was not carried out. "
                "Try again later."
            )

        def input_of(call: dict[str, Any]) -> Any:
            if input is not None:
                return input(call)
            return {
                name: value
                for name, value in call.items()
                if name not in resolved and not isinstance(value, Context)
            }

        def answer(result: Any) -> Any:
            return result.value if isinstance(result, Done) else tool_result_for(result, approval_url=approval_url)

        if inspect.iscoroutinefunction(tool):

            @functools.wraps(tool)
            async def guarded_async(*args: Any, **kwargs: Any) -> Any:
                call = read_call(args, kwargs)
                try:
                    if identify is None:
                        principal = from_token()
                    else:
                        found = identify(call)
                        if inspect.isawaitable(found):
                            found = await found
                        principal = who_is(found)
                except Exception as error:
                    return unidentified(error)

                started = False

                def handler() -> Any:
                    nonlocal started
                    started = True
                    return tool(*args, **kwargs)

                try:
                    result = await leash.run_async(
                        principal,
                        action,
                        input_of(call),
                        handler,
                        outcome=_tool_outcome,
                        wait_for_approval_ms=wait_for_approval_ms,
                    )
                except Exception as error:
                    # An error from your function is yours: it goes on to the SDK as it would without the guard.
                    if started:
                        raise
                    return unchecked(error)
                return answer(result)

            return guarded_async

        @functools.wraps(tool)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            call = read_call(args, kwargs)
            try:
                principal = from_token() if identify is None else who_is(identify(call))
            except Exception as error:
                return unidentified(error)

            started = False

            def handler() -> Any:
                nonlocal started
                started = True
                return tool(*args, **kwargs)

            try:
                result = leash.run(
                    principal,
                    action,
                    input_of(call),
                    handler,
                    outcome=_tool_outcome,
                    wait_for_approval_ms=wait_for_approval_ms,
                )
            except Exception as error:
                if started:
                    raise
                return unchecked(error)
            return answer(result)

        return guarded

    return decorate
