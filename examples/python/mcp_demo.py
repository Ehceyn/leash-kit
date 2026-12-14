"""An agent works through the bookkeeping MCP server, over real HTTP with a
bearer token, and this prints what the agent is told.

    python mcp_demo.py
"""

import asyncio
import json
import re
import socket

import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from books import ASSISTANT_GRANT, build_server, create_leash
from leash_kit import MemoryStore


def say(text=""):
    # Ids and times differ from run to run. Leaving them out keeps the printout the same every time.
    text = re.sub(r"(gr|ap)_[0-9a-f]{32}", r"\1_...", text)
    print(re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+Z", "<time>", text))


async def main():
    leash = create_leash(MemoryStore())
    grant = leash.grants.create(**ASSISTANT_GRANT)

    # The product's side: the MCP server on a free port of this machine.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    url = "http://127.0.0.1:%d/mcp" % listener.getsockname()[1]
    web = uvicorn.Server(uvicorn.Config(build_server(leash, url).streamable_http_app(), log_level="warning"))
    serving = asyncio.create_task(web.serve(sockets=[listener]))
    while not web.started:
        await asyncio.sleep(0.01)

    # The agent's side: an ordinary MCP client that sends its access token.
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer token-of-the-assistant"}) as http:
        async with Client(streamable_http_client(url, http_client=http)) as agent:

            async def agent_calls(tool, args=None):
                result = await agent.call_tool(tool, args or {})
                told = "".join(getattr(part, "text", "") for part in result.content)
                say("  %s %s" % (tool, json.dumps(args or {}, separators=(",", ":"))))
                for line in told.split("\n"):
                    say("    %s %s" % ("!" if result.is_error else ">", line))

            say('The agent uses the tools. ">" is a result, "!" an error result that tells the agent nothing was done.')
            say()
            await agent_calls("list_invoices")
            await agent_calls("pay_supplier", {"supplier": "Hartmann GmbH", "amount": 120})
            await agent_calls("delete_invoice", {"id": "INV-1042"})
            await agent_calls("pay_supplier", {"supplier": "Nordwind Logistik", "amount": 1200})

            say()
            say("Ada approves the request in the product.")
            say()
            # The kit's own calls are plain functions. In async code they belong in a worker thread.
            for request in await asyncio.to_thread(leash.approvals.list, status="pending"):
                await asyncio.to_thread(leash.approvals.approve, request.id, by="ada")
                say("  approved: %s" % request.summary)

            say()
            say("The agent calls the tool again with the same arguments, as it was told to.")
            say()
            await agent_calls("pay_supplier", {"supplier": "Nordwind Logistik", "amount": 1200})

            say()
            say("Ada switches the agent off.")
            say()
            await asyncio.to_thread(leash.grants.revoke, grant.id, by="ada")
            await agent_calls("list_invoices")

    say()
    say("A caller without a valid token does not reach the tools at all.")
    say()
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer something-else"}) as http:
        response = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    say("  HTTP %d" % response.status_code)

    say()
    check = await asyncio.to_thread(leash.record.verify)
    say("The record: %d entries, %s." % (check.checked, "intact" if check.ok else "NOT intact"))

    web.should_exit = True
    await serving


asyncio.run(main())
