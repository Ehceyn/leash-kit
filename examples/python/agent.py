"""Stands in for an agent: calls one tool of the bookkeeping MCP server and
prints what comes back. For trying mcp_server.py without an agent at hand.

    python agent.py list_invoices
    python agent.py pay_supplier '{"supplier":"Nordwind Logistik","amount":1200}'
"""

import asyncio
import json
import os
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def main(tool, arguments="{}"):
    url = os.environ.get("BOOKS_URL", "http://127.0.0.1:3000/mcp")
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer token-of-the-assistant"}) as http:
        async with Client(streamable_http_client(url, http_client=http)) as agent:
            result = await agent.call_tool(tool, json.loads(arguments))
    print("".join(getattr(part, "text", "") for part in result.content))
    return 1 if result.is_error else 0


if len(sys.argv) < 2:
    print("Usage: python agent.py <tool> ['<arguments as JSON>']\nTools: list_invoices, pay_supplier, delete_invoice")
    sys.exit(2)
sys.exit(asyncio.run(main(*sys.argv[1:3])))
