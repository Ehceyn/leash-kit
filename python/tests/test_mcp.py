"""The MCP adapter, tested against the real SDK: a server and a client joined in memory.

Every test runs four ways: on both protocol lines the SDK speaks (the 2025
handshake and the 2026 direct calls), with tools written as async functions
and as plain ones. The validated access token is put where the SDK's bearer
middleware puts it for a real HTTP request.
"""

from __future__ import annotations

import threading
from typing import Annotated, Any, Optional

import pytest

pytest.importorskip("mcp.server.mcpserver")

import anyio  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.server.auth.middleware.auth_context import auth_context_var  # noqa: E402
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser  # noqa: E402
from mcp.server.auth.provider import AccessToken  # noqa: E402
from mcp.server.mcpserver import Context, MCPServer, Resolve  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.server.mcpserver.resolve import Elicit  # noqa: E402
from mcp.types import CallToolResult, ElicitResult, InputRequiredResult, TextContent  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from leash_kit import Denied, LeashError, Principal  # noqa: E402
from leash_kit.mcp import guard, principal_from_access_token, tool_result_for  # noqa: E402

from helpers import AGENT, USER, FlakyStore, bookkeeper, fails, pending, setup  # noqa: E402

#: What a token verifier hands the SDK after it has validated an access token.
TOKEN = AccessToken(token="opaque", client_id=AGENT, scopes=["books"], subject=USER)
CANCELLED = "the call was cancelled while the action was being carried out"


class Receipt(BaseModel):
    paid: float
    to: str


class Confirmation(BaseModel):
    confirm: bool


# Resolvers: functions the SDK runs before a tool to fill in a parameter the agent does not send.
def region_of(ctx: Context) -> str:
    return "eu"


def confirmed(amount: float) -> Elicit[Confirmation]:
    return Elicit("Pay %g?" % amount, Confirmation)


def books(leash, ran, flavour, **options) -> MCPServer:
    """A bookkeeping server whose tools are behind the guard."""
    server = MCPServer("books")

    def pay(amount: float, to: str) -> Any:
        ran.append("pay_supplier %g %s" % (amount, to))
        if to == "Closed Account":
            return CallToolResult(content=[TextContent(type="text", text="The bank refused the payment.")], is_error=True)
        if to == "Crash":
            raise RuntimeError("the bank is unreachable")
        if to == "Told":
            raise ToolError("the bank said no")
        return "Paid %g to %s." % (amount, to)

    if flavour == "async":

        @server.tool()
        @guard(leash, "invoices.read", **options)
        async def list_invoices() -> str:
            """Lists the open invoices."""
            ran.append("list_invoices")
            return "INV-1: 120.00"

        @server.tool()
        @guard(leash, "payments.create", **options)
        async def pay_supplier(amount: float, to: str) -> str:
            """Pays a supplier."""
            await anyio.sleep(0)
            return pay(amount, to)

    else:

        @server.tool()
        @guard(leash, "invoices.read", **options)
        def list_invoices() -> str:
            """Lists the open invoices."""
            ran.append("list_invoices")
            return "INV-1: 120.00"

        @server.tool()
        @guard(leash, "payments.create", **options)
        def pay_supplier(amount: float, to: str) -> str:
            """Pays a supplier."""
            return pay(amount, to)

    return server


class Rig:
    def __init__(self, client: Client, ran: list[str]) -> None:
        self.client = client
        self.ran = ran

    async def call(self, name: str, arguments: Optional[dict[str, Any]] = None, token: Any = TOKEN):
        """Calls a tool the way a request with this access token would. ``None``: a call without a token."""
        reset = auth_context_var.set(None if token is None else AuthenticatedUser(token))
        try:
            result = await self.client.call_tool(name, arguments)
        finally:
            auth_context_var.reset(reset)
        text = "".join(part.text for part in result.content if getattr(part, "type", None) == "text")
        return text, result.is_error is True


@pytest.fixture(params=["legacy/async", "legacy/plain", "modern/async", "modern/plain"])
def way(request):
    line, flavour = request.param.split("/")
    return ("legacy" if line == "legacy" else "auto"), flavour


def serve(way, leash, test, backend="asyncio", **options):
    """Starts the bookkeeping server with a client connected to it, and runs the test against them."""
    mode, flavour = way
    ran: list[str] = []

    async def main():
        async with Client(books(leash, ran, flavour, **options), mode=mode) as client:
            assert client.protocol_version == ("2025-11-25" if mode == "legacy" else "2026-07-28")
            return await test(Rig(client, ran))

    return anyio.run(main, backend=backend)


class TestAGuardedMcpServer:
    def test_carries_out_what_the_grant_allows_with_and_without_arguments(self, way):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert await rig.call("list_invoices") == ("INV-1: 120.00", False)
            assert await rig.call("pay_supplier", {"amount": 120, "to": "Acme Ltd"}) == ("Paid 120 to Acme Ltd.", False)
            assert rig.ran == ["list_invoices", "pay_supplier 120 Acme Ltd"]

        serve(way, kit.leash, test)
        assert [
            [entry["type"], entry["action"], entry["agent"], entry["user"], entry["grant"], entry.get("input", "none")]
            for entry in kit.entries()[1:]
        ] == [
            ["action.allowed", "invoices.read", AGENT, USER, grant.id, {}],
            ["action.completed", "invoices.read", AGENT, USER, grant.id, "none"],
            ["action.allowed", "payments.create", AGENT, USER, grant.id, {"amount": 120, "to": "Acme Ltd"}],
            ["action.completed", "payments.create", AGENT, USER, grant.id, "none"],
        ]
        assert kit.errors == []

    def test_shows_the_agent_the_tool_as_its_author_wrote_it(self, way):
        kit = setup()

        async def test(rig):
            tools = {tool.name: tool for tool in (await rig.client.list_tools()).tools}
            assert sorted(tools) == ["list_invoices", "pay_supplier"]
            assert tools["pay_supplier"].description == "Pays a supplier."
            schema = tools["pay_supplier"].input_schema
            assert sorted(schema["properties"]) == ["amount", "to"]
            assert sorted(schema["required"]) == ["amount", "to"]
            assert tools["list_invoices"].input_schema["properties"] == {}

        serve(way, kit.leash, test)
        assert kit.leash.actions == [], "guarding a tool defines nothing by itself"

    def test_refuses_what_the_grant_does_not_allow_and_tells_the_agent_plainly(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert await rig.call("pay_supplier", {"amount": 20000, "to": "Acme Ltd"}) == (
                'Refused. Rule 4 of the grant refuses "payments.create". The action was not carried out.',
                True,
            )
            assert rig.ran == []

        serve(way, kit.leash, test)
        assert kit.types() == ["grant.created", "action.denied"]

    def test_refuses_an_agent_without_a_grant(self, way):
        kit = setup()

        async def test(rig):
            assert await rig.call("list_invoices") == (
                'Refused. Agent "%s" has no grant to act for user "%s". The action was not carried out.' % (AGENT, USER),
                True,
            )
            assert rig.ran == []

        serve(way, kit.leash, test)

    def test_holds_a_call_that_needs_approval_and_carries_it_out_once_after_a_person_said_yes(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        arguments = {"amount": 900, "to": "Acme Ltd"}

        async def test(rig):
            text, is_error = await rig.call("pay_supplier", arguments)
            (request,) = kit.leash.approvals.list(status="pending")
            assert is_error is True
            assert text == (
                "Not carried out: this action needs a person's approval first. "
                'Rule 3 of the grant asks for a person\'s approval of "payments.create". '
                "Note on the rule: Payments above 500 need a person. "
                "Request %s is waiting for a decision until 2026-12-12T09:00:00.000Z. " % request.id
                + "A person can decide it here: https://books.example/approvals/%s " % request.id
                + "Once it is approved, call this tool again with exactly the same arguments."
            )
            assert rig.ran == []

            kit.leash.approvals.approve(request.id, by=USER)
            assert await rig.call("pay_supplier", arguments) == ("Paid 900 to Acme Ltd.", False)
            assert rig.ran == ["pay_supplier 900 Acme Ltd"]
            assert (await rig.call("pay_supplier", arguments))[1] is True, "one approval, one payment"
            assert rig.ran == ["pay_supplier 900 Acme Ltd"]

        serve(way, kit.leash, test, approval_url=lambda approval: "https://books.example/approvals/" + approval.id)
        assert kit.types() == [
            "grant.created",
            "approval.requested",
            "approval.approved",
            "action.allowed",
            "action.completed",
            "approval.requested",
        ]

    def test_can_wait_for_the_person(self, way):
        def soon(approval):
            timer = threading.Timer(0.05, lambda: kit.leash.approvals.approve(approval.id, by=USER))
            timer.daemon = True
            timer.start()

        kit = setup(notify=soon)
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert await rig.call("pay_supplier", {"amount": 900, "to": "Acme Ltd"}) == ("Paid 900 to Acme Ltd.", False)

        serve(way, kit.leash, test, wait_for_approval_ms=10000)
        assert kit.types()[-2:] == ["action.allowed", "action.completed"]

    def test_stops_at_once_when_the_grant_is_revoked(self, way):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert (await rig.call("list_invoices"))[1] is False
            kit.leash.grants.revoke(grant.id, by=USER)
            assert await rig.call("list_invoices") == (
                'Refused. The grant of agent "%s" was revoked. The action was not carried out.' % AGENT,
                True,
            )
            assert rig.ran == ["list_invoices"]

        serve(way, kit.leash, test)

    def test_records_a_tool_that_reports_an_error_and_a_tool_that_raises(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert await rig.call("pay_supplier", {"amount": 50, "to": "Closed Account"}) == (
                "The bank refused the payment.",
                True,
            )
            text, is_error = await rig.call("pay_supplier", {"amount": 50, "to": "Crash"})
            assert is_error is True and "pay_supplier" in text
            text, is_error = await rig.call("pay_supplier", {"amount": 50, "to": "Told"})
            assert is_error is True and "the bank said no" in text

        serve(way, kit.leash, test)
        failed = [entry["error"] for entry in kit.entries() if entry["type"] == "action.failed"]
        assert failed == ["The bank refused the payment.", "the bank is unreachable", "the bank said no"]
        assert kit.types().count("action.completed") == 0
        assert kit.errors == [], "an error of the tool is the tool's, not a problem of the check"

    def test_never_reaches_the_guard_with_arguments_the_tool_does_not_accept(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert (await rig.call("pay_supplier", {"amount": "a lot", "to": "Acme Ltd"}))[1] is True
            assert (await rig.call("pay_supplier", {"to": "Acme Ltd"}))[1] is True
            assert rig.ran == []

        serve(way, kit.leash, test)
        assert kit.types() == ["grant.created"], "the SDK turned the call away before the tool was reached"

    def test_refuses_when_the_caller_cannot_be_identified(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            text, is_error = await rig.call("list_invoices", token=None)
            assert is_error is True
            assert text.startswith(
                "Refused. The caller could not be identified: the call carries no validated access token."
            )
            assert text.endswith("The action was not carried out.")

            no_user = AccessToken(token="opaque", client_id=AGENT, scopes=[])
            text, is_error = await rig.call("list_invoices", token=no_user)
            assert is_error is True
            assert text == (
                'Refused. The caller could not be identified: the token has no "sub" claim naming the person. '
                "The action was not carried out."
            )
            itself = AccessToken(token="opaque", client_id=AGENT, scopes=[], subject=AGENT)
            text, is_error = await rig.call("list_invoices", token=itself)
            assert is_error is True and "acting for itself, not for a person" in text
            assert rig.ran == []

        serve(way, kit.leash, test)
        assert kit.types() == ["grant.created"]
        assert kit.contexts() == ['identifying the caller of "invoices.read"'] * 3, "the product hears about them"

    def test_refuses_when_the_permission_check_cannot_be_completed(self, way):
        store = FlakyStore()
        kit = setup(store)
        kit.leash.grants.create(**bookkeeper())

        def refuse(operation, target):
            raise OSError("connection refused: db.internal:5432")

        async def test(rig):
            store.before = refuse
            text, is_error = await rig.call("list_invoices")
            assert (text, is_error) == (
                "Refused. The permission check could not be completed, so the action was not carried out. "
                "Try again later.",
                True,
            )
            assert rig.ran == []
            assert "db.internal" not in text, "what went wrong inside is not told to the agent"

        serve(way, kit.leash, test)
        assert kit.contexts() == ['checking "invoices.read"']

    def test_reads_the_agent_and_the_person_from_the_token_as_the_product_says(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(agent_id="agent-acting", user_id="user-bob", tenant_id="acme"))
        # A token that names the acting agent (RFC 8693 "act") and carries the customer in a claim of the product's own.
        token = AccessToken(
            token="opaque",
            client_id="some-client",
            scopes=[],
            subject="user-bob",
            claims={"act": {"sub": "agent-acting"}, "org": "acme", "sub": "overridden", "client_id": "overridden"},
        )

        async def test(rig):
            assert (await rig.call("list_invoices", token=token))[1] is False
            text, is_error = await rig.call("list_invoices", token=TOKEN)
            assert is_error is True and 'no "org" claim' in text

        serve(way, kit.leash, test, tenant_claim="org")
        entry = kit.entries("acme")[-1]
        assert [entry["agent"], entry["user"], entry["tenant"]] == ["agent-acting", "user-bob", "acme"]

    def test_lets_the_product_say_who_is_calling(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(agent_id="agent-acting", user_id="user-bob", tenant_id="acme"))
        seen = []

        def from_session(call):
            seen.append(dict(call))
            return Principal("agent-acting", "user-bob", "acme")

        async def test(rig):
            assert (await rig.call("list_invoices", token=None))[1] is False
            assert (await rig.call("pay_supplier", {"amount": 5, "to": "Acme Ltd"}, token=None))[1] is False

        serve(way, kit.leash, test, identify=from_session)
        assert seen == [{}, {"amount": 5, "to": "Acme Ltd"}]
        assert kit.types("acme")[-2:] == ["action.allowed", "action.completed"]

        as_dict = setup()
        as_dict.leash.grants.create(**bookkeeper())

        async def allowed(rig):
            assert (await rig.call("list_invoices", token=None))[1] is False

        serve(way, as_dict.leash, allowed, identify=lambda call: {"agent_id": AGENT, "user_id": USER})

        def locked(call):
            raise RuntimeError("session table is locked")

        def leaking(call):
            raise LeashError("store", "connection refused: db.internal:5432")

        # Only what the kit says about the token is passed on. Any other error may hold what an agent must not see.
        for broken in (locked, leaking, lambda call: None, lambda call: "agent-books", lambda call: {"agent_id": AGENT}):
            failing = setup()
            failing.leash.grants.create(**bookkeeper())

            async def refused(rig):
                assert await rig.call("list_invoices", token=None) == (
                    "Refused. The caller could not be identified. The action was not carried out.",
                    True,
                )
                assert rig.ran == []

            serve(way, failing.leash, refused, identify=broken)
            assert failing.contexts() == ['identifying the caller of "invoices.read"']
            assert failing.types() == ["grant.created"]

    def test_takes_an_async_identify_for_async_tools_and_says_so_for_plain_ones(self, way):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def lookup(call):
            await anyio.sleep(0)
            return Principal(AGENT, USER)

        async def test(rig):
            return await rig.call("list_invoices", token=None)

        text, is_error = serve(way, kit.leash, test, identify=lookup)
        if way[1] == "async":
            assert (text, is_error) == ("INV-1: 120.00", False)
        else:
            assert (text, is_error) == (
                "Refused. The caller could not be identified. The action was not carried out.",
                True,
            )
            assert '"identify" must return a Principal' in str(kit.errors[0][0])
            assert kit.types() == ["grant.created"]

    def test_holds_the_limits_when_many_calls_arrive_at_once(self, way):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        answers = []

        async def test(rig):
            async def one(n):
                answers.append(await rig.call("pay_supplier", {"amount": n + 1, "to": "Acme Ltd"}))

            async with anyio.create_task_group() as group:
                for n in range(20):
                    group.start_soon(one, n)
            assert len(rig.ran) == 5

        serve(way, kit.leash, test)
        assert sum(1 for _, is_error in answers if not is_error) == 5
        assert {text for text, is_error in answers if is_error} == {
            "Refused. Limit 1 of the grant is reached: at most 5 actions per day (UTC). Used so far: 5. "
            "This call needs 1. The action was not carried out."
        }
        assert kit.leash.grants.usage(grant.id)[0].used == 5
        assert kit.leash.record.verify().ok

    def test_works_on_trio(self, way):
        pytest.importorskip("trio")
        kit = setup()
        kit.leash.grants.create(**bookkeeper())

        async def test(rig):
            assert await rig.call("list_invoices") == ("INV-1: 120.00", False)
            assert await rig.call("pay_supplier", {"amount": 120, "to": "Acme Ltd"}) == ("Paid 120 to Acme Ltd.", False)
            assert (await rig.call("pay_supplier", {"amount": 20000, "to": "Acme Ltd"}))[1] is True
            assert (await rig.call("pay_supplier", {"amount": 900, "to": "Acme Ltd"}))[1] is True
            assert (await rig.call("pay_supplier", {"amount": 5, "to": "Crash"}))[1] is True

        serve(way, kit.leash, test, backend="trio")
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.completed",
            "action.denied",
            "approval.requested",
            "action.allowed",
            "action.failed",
        ]
        assert kit.errors == []


@pytest.fixture(params=["legacy", "auto"])
def mode(request):
    return request.param


def connect(server, test, mode, **client_options):
    async def main():
        async with Client(server, mode=mode, **client_options) as client:
            return await test(Rig(client, []))

    return anyio.run(main)


class TestWhatTheGuardTakesAsTheCallsInput:
    def test_leaves_out_what_the_sdk_fills_in_by_itself(self, mode):
        kit = setup()
        kit.leash.grants.create(**bookkeeper(rules=[{"action": "*", "effect": "allow"}]))
        server = MCPServer("books")
        seen = []

        def identify(call):
            seen.append(call)
            return Principal(AGENT, USER)

        @server.tool()
        @guard(kit.leash, "invoices.read", identify=identify)
        async def read_invoice(id: int, ctx: Context, region: Annotated[str, Resolve(region_of)], note: str = "none") -> str:
            return "invoice %d (%s) %s request=%s" % (id, region, note, bool(ctx.request_id))

        @server.tool()
        @guard(kit.leash, "invoices.list", identify=identify)
        def list_some(ctx: Context, limit: int = 10) -> str:
            return "the first %d" % limit

        async def test(rig):
            tools = {tool.name: tool for tool in (await rig.client.list_tools()).tools}
            assert sorted(tools["read_invoice"].input_schema["properties"]) == ["id", "note"]
            assert await rig.call("read_invoice", {"id": 7}) == ("invoice 7 (eu) none request=True", False)
            assert await rig.call("list_some") == ("the first 10", False)

        connect(server, test, mode)
        inputs = [entry["input"] for entry in kit.entries() if entry["type"] == "action.allowed"]
        assert inputs == [{"id": 7, "note": "none"}, {"limit": 10}]
        assert isinstance(seen[0]["ctx"], Context) and seen[0]["region"] == "eu"
        assert sorted(seen[0]) == ["ctx", "id", "note", "region"]

    def test_takes_the_input_the_product_builds(self, mode):
        kit = setup()
        kit.leash.grants.create(
            **bookkeeper(
                rules=[
                    {"action": "payments.create", "effect": "allow"},
                    {"action": "payments.create", "effect": "deny", "when": [{"arg": "cents", "op": "gt", "value": 50000}]},
                ]
            )
        )
        server = MCPServer("books")

        @server.tool()
        @guard(kit.leash, "payments.create", input=lambda call: {"cents": round(call["amount"] * 100), "to": call["to"]})
        async def pay_supplier(amount: float, to: str) -> str:
            return "paid"

        async def test(rig):
            assert await rig.call("pay_supplier", {"amount": 12.5, "to": "Acme Ltd"}) == ("paid", False)
            assert (await rig.call("pay_supplier", {"amount": 900, "to": "Acme Ltd"}))[1] is True

        connect(server, test, mode)
        assert kit.entries()[1]["input"] == {"cents": 1250, "to": "Acme Ltd"}
        assert kit.types() == ["grant.created", "action.allowed", "action.completed", "action.denied"]

    def test_refuses_the_call_when_the_products_input_cannot_be_built(self, mode):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        server = MCPServer("books")
        ran = []

        @server.tool()
        @guard(kit.leash, "invoices.read", input=lambda call: call["missing"])
        def read_invoice(id: int) -> str:
            ran.append(id)
            return "invoice"

        async def test(rig):
            return await rig.call("read_invoice", {"id": 1})

        text, is_error = connect(server, test, mode)
        assert is_error is True and text.startswith("Refused. The permission check could not be completed")
        assert ran == []
        assert kit.contexts() == ['checking "invoices.read"']

    def test_keeps_structured_results_and_still_refuses_plainly(self, mode):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        server = MCPServer("books")

        @server.tool()
        @guard(kit.leash, "payments.create")
        async def pay_supplier(amount: float, to: str) -> Receipt:
            return Receipt(paid=amount, to=to)

        @server.tool()
        @guard(kit.leash, "invoices.read")
        def count_invoices() -> int:
            return 3

        async def test(rig):
            reset = auth_context_var.set(AuthenticatedUser(TOKEN))
            try:
                paid = await rig.client.call_tool("pay_supplier", {"amount": 12.5, "to": "Acme Ltd"})
                assert paid.is_error is not True
                assert paid.structured_content == {"paid": 12.5, "to": "Acme Ltd"}
                counted = await rig.client.call_tool("count_invoices")
                assert counted.structured_content == {"result": 3}
                refused = await rig.client.call_tool("pay_supplier", {"amount": 20000, "to": "Acme Ltd"})
                assert refused.is_error is True and refused.structured_content is None
                assert refused.content[0].text.startswith("Refused. Rule 4 of the grant refuses")
            finally:
                auth_context_var.reset(reset)

        connect(server, test, mode)
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.completed",
            "action.denied",
        ]

    def test_counts_a_call_once_when_the_sdk_asks_the_person_something_first(self, mode):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        server = MCPServer("books")
        asked = []
        ran = []

        @server.tool()
        @guard(kit.leash, "payments.create")
        async def pay_supplier(amount: float, to: str, answer: Annotated[Confirmation, Resolve(confirmed)]) -> str:
            ran.append(answer.confirm)
            return "Paid %g to %s." % (amount, to)

        async def answer_yes(context, params):
            asked.append(params.message)
            return ElicitResult(action="accept", content={"confirm": True})

        async def test(rig):
            return await rig.call("pay_supplier", {"amount": 50, "to": "Acme Ltd"})

        assert connect(server, test, mode, elicitation_callback=answer_yes) == ("Paid 50 to Acme Ltd.", False)
        assert asked == ["Pay 50?"] and ran == [True]
        assert kit.types() == ["grant.created", "action.allowed", "action.completed"]
        assert kit.entries()[1]["input"] == {"amount": 50, "to": "Acme Ltd"}
        assert kit.leash.grants.usage(grant.id)[0].used == 1


class TestWhenTheAgentGivesUpOnACall:
    def test_records_a_tool_that_was_cancelled_half_way_as_failed(self, mode):
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        server = MCPServer("books")
        started = []

        @server.tool()
        @guard(kit.leash, "payments.create")
        async def pay_supplier(amount: float, to: str) -> str:
            started.append(True)
            await anyio.sleep(60)
            return "paid"

        async def test(rig):
            with anyio.move_on_after(5) as scope:
                async with anyio.create_task_group() as group:

                    async def call():
                        await rig.call("pay_supplier", {"amount": 5, "to": "Acme Ltd"})

                    group.start_soon(call)
                    while not started:
                        await anyio.sleep(0.005)
                    group.cancel_scope.cancel()
            assert not scope.cancelled_caught
            # The server hears of the cancellation a moment later.
            with anyio.fail_after(10):
                while "action.failed" not in kit.types():
                    await anyio.sleep(0.01)

        connect(server, test, mode)
        assert kit.types() == ["grant.created", "action.allowed", "action.failed"]
        assert kit.entries()[-1]["error"] == CANCELLED
        assert kit.errors == []


class TestTheMcpAdapterByItself:
    def test_reads_a_principal_from_the_sdks_access_token(self):
        assert principal_from_access_token(TOKEN) == Principal(AGENT, USER)
        with_tenant = AccessToken(token="t", client_id="agent-1", scopes=[], subject="user-1", claims={"tenant": "t1"})
        assert principal_from_access_token(with_tenant, tenant_claim="tenant") == Principal("agent-1", "user-1", "t1")
        # A verifier that keeps everything in the claims and fills in nothing else but the client.
        in_claims = AccessToken(token="t", client_id="agent-1", scopes=[], claims={"sub": "user-1"})
        assert principal_from_access_token(in_claims) == Principal("agent-1", "user-1")
        named = AccessToken(token="t", client_id="gateway", scopes=[], subject="x", claims={"uid": "user-1", "bot": "agent-9"})
        assert principal_from_access_token(named, user_claim="uid", agent_claim="bot") == Principal("agent-9", "user-1")
        with fails("identity", "carries no validated access token"):
            principal_from_access_token(None)
        with fails("identity"):
            principal_from_access_token(AccessToken(token="t", client_id="agent-1", scopes=[]))
        with fails("identity", "acting for itself"):
            principal_from_access_token(AccessToken(token="t", client_id="same", scopes=[], subject="same"))

    def test_words_a_refusal_and_a_wait_for_the_agent(self):
        refusal = tool_result_for(Denied(action="a", code="not_allowed", message='No rule of the grant allows "a".'))
        assert isinstance(refusal, CallToolResult)
        assert refusal.is_error is True
        assert [part.text for part in refusal.content] == [
            'Refused. No rule of the grant allows "a". The action was not carried out.'
        ]
        kit = setup()
        kit.leash.grants.create(**bookkeeper())
        waiting = pending(kit.leash.authorize(Principal(AGENT, USER), "payments.create", {"amount": 900}))
        text = tool_result_for(waiting).content[0].text
        assert text.startswith("Not carried out: this action needs a person's approval first. Rule 3 of the grant")
        assert text.endswith("Once it is approved, call this tool again with exactly the same arguments.")
        assert "A person can decide it here" not in text

    def test_gives_a_call_back_when_the_tool_asks_the_client_for_more_input_first(self):
        kit = setup()
        grant = kit.leash.grants.create(**bookkeeper(limits=[{"max": 5, "per": "day"}]))
        rounds = []
        question = InputRequiredResult(request_state="round-1")

        @guard(kit.leash, "invoices.read", identify=lambda call: Principal(AGENT, USER))
        async def read_invoice(id: int) -> Any:
            rounds.append(id)
            return question if len(rounds) == 1 else "done"

        @guard(kit.leash, "invoices.read", identify=lambda call: Principal(AGENT, USER))
        def read_plainly(id: int) -> Any:
            rounds.append(id)
            return question if len(rounds) == 3 else "done"

        async def main():
            assert await read_invoice(1) is question
            assert kit.leash.grants.usage(grant.id)[0].used == 0, "a round that only asked a question does not count"
            assert await read_invoice(id=1) == "done"

        anyio.run(main)
        assert kit.leash.grants.usage(grant.id)[0].used == 1
        assert read_plainly(1) is question
        assert read_plainly(1) == "done"
        assert kit.types() == [
            "grant.created",
            "action.allowed",
            "action.released",
            "action.allowed",
            "action.completed",
            "action.allowed",
            "action.released",
            "action.allowed",
            "action.completed",
        ]

    def test_checks_the_name_of_the_action_it_guards_and_defines_nothing_by_itself(self):
        kit = setup()

        @guard(kit.leash, "invoices.read")
        async def list_invoices() -> str:
            """Lists the open invoices."""
            return ""

        # Guarding one tool must not make a grant for the product's other actions look like a typing mistake.
        assert kit.leash.actions == []
        assert (list_invoices.__name__, list_invoices.__doc__) == ("list_invoices", "Lists the open invoices.")
        kit.leash.grants.create(**bookkeeper())
        with fails("invalid_request"):
            guard(kit.leash, "not a name")
        # The check for typing mistakes starts when the product defines its actions.
        kit.leash.define_action("invoices.read")
        with fails("invalid_grant", "matches none of the actions"):
            kit.leash.grants.create(**bookkeeper(user_id="user-bob", rules=[{"action": "invoice.read", "effect": "allow"}]))
        with pytest.raises(TypeError, match="takes the Leash first"):
            guard("invoices.read", kit.leash)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="decorates a tool's function"):
            guard(kit.leash, "invoices.read")("list_invoices")  # type: ignore[arg-type]

    def test_keeps_what_the_product_said_about_an_action_it_had_defined(self):
        kit = setup()
        kit.leash.define_action("payments.create", describe=lambda given, args: "Pay %s" % given["amount"])
        kit.leash.grants.create(**bookkeeper(), allow_unknown_actions=True)

        @guard(kit.leash, "payments.create", identify=lambda call: Principal(AGENT, USER))
        def pay_supplier(amount: float) -> str:
            return "paid"

        result = pay_supplier(900)
        assert result.is_error is True
        (request,) = kit.leash.approvals.list(status="pending")
        assert request.summary == "Pay 900"
