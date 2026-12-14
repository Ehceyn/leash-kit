"""A pretend bookkeeping product with an MCP server for agents.

Everything the kit adds is marked "leash-kit". The rest is what an MCP server
looks like without it.
"""

import sys
from typing import Annotated

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import Field

from leash_kit import Leash
from leash_kit.mcp import guard

# ------------------------------------------------------------ the product

invoices = [
    {"id": "INV-1042", "supplier": "Hartmann GmbH", "amount": 120},
    {"id": "INV-1043", "supplier": "Nordwind Logistik", "amount": 1200},
    {"id": "INV-1044", "supplier": "Hartmann GmbH", "amount": 1900},
]


def money(amount):
    return "%.2f EUR" % amount


# ---------------------------------------------------------------- the kit


def create_leash(store):
    """leash-kit: one Leash for the product, on the store the product chooses."""

    def notify(approval):
        # Tell the person that something waits for them: an e-mail, a push message, a badge.
        print("[books] %s is asked to approve: %s" % (approval.user_id, approval.summary or approval.action), file=sys.stderr)

    leash = Leash(store, notify=notify)
    leash.define_action("invoices.read", title="Read invoices")
    leash.define_action("invoices.delete", title="Delete an invoice")
    leash.define_action(
        "payments.create",
        title="Pay a supplier",
        describe=lambda input, args: "Pay %s to %s" % (money(input["amount"]), input["supplier"]),
    )
    return leash


#: What Ada lets her bookkeeping assistant do. In a real product this comes from a settings screen.
ASSISTANT_GRANT = {
    "agent_id": "books-assistant",
    "user_id": "ada",
    "label": "Bookkeeping assistant",
    "rules": [
        {"action": "invoices.read", "effect": "allow"},
        {"action": "payments.create", "effect": "allow"},
        {"action": "payments.create", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
        {"action": "invoices.delete", "effect": "deny", "note": "Agents never delete invoices."},
    ],
    "limits": [
        {"max": 50, "per": "day"},
        {"action": "payments.create", "max": 3000, "per": "day", "sum": "amount"},
    ],
}

# ------------------------------------------------------------------ login


class DemoTokens:
    """Stands in for your login system.

    A real verifier checks the token's signature, or asks the login system
    about it, and returns what the token says. The kit reads two things from
    the result: the agent (``client_id``) and the person (``subject``).
    """

    async def verify_token(self, token):
        if token != "token-of-the-assistant":
            return None
        return AccessToken(token=token, client_id="books-assistant", scopes=["books"], subject="ada")


# --------------------------------------------------------- the MCP server


def approval_url(approval):
    """Where a person decides a request. The agent is given this address to show to its user."""
    return "https://books.example/approvals/%s" % approval.id


def build_server(leash, url):
    """The MCP server. Each tool's function is put behind ``guard``, and that is the whole integration."""
    server = MCPServer(
        "books",
        token_verifier=DemoTokens(),
        auth=AuthSettings(issuer_url="https://login.example", resource_server_url=url, validate_token_resource=False),
        log_level="WARNING",
    )

    @server.tool()
    @guard(leash, "invoices.read")  # leash-kit: "invoices.read" is the name this action has in grants.
    def list_invoices() -> str:
        """Lists the open invoices."""
        return "\n".join("%s: %s to %s" % (i["id"], money(i["amount"]), i["supplier"]) for i in invoices)

    @server.tool()
    @guard(leash, "payments.create", approval_url=approval_url)
    def pay_supplier(supplier: str, amount: Annotated[float, Field(gt=0)]) -> str:
        """Pays a supplier."""
        return "Paid %s to %s." % (money(amount), supplier)

    @server.tool()
    @guard(leash, "invoices.delete")
    def delete_invoice(id: str) -> str:
        """Deletes an invoice."""
        return "Deleted %s." % id

    return server
