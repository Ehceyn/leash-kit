/**
 * An agent works through the bookkeeping MCP server, over real HTTP with a
 * bearer token, and this prints what the agent is told.
 *
 *   node mcp-demo.ts
 */
import { Client, StreamableHTTPClientTransport } from '@modelcontextprotocol/client';
import { MemoryStore } from 'leash-kit';

import { assistantGrant, createLeash, listen } from './books.ts';

// Ids and times differ from run to run. Leaving them out keeps the printout the same every time.
const steady = (text: string) => text.replace(/(gr|ap)_[0-9a-f]{32}/g, '$1_...').replace(/\d{4}-\d\d-\d\dT[0-9:.]+Z/g, '<time>');
const say = (text = '') => console.log(steady(text));

const leash = createLeash(new MemoryStore());
const grant = await leash.grants.create(assistantGrant);
const server = await listen(leash, 0);

// The agent's side: an ordinary MCP client that sends its access token.
const agent = new Client({ name: 'bookkeeping-assistant', version: '1.0.0' });
await agent.connect(new StreamableHTTPClientTransport(new URL(server.url), { authProvider: { token: async () => 'token-of-the-assistant' } }));

async function agentCalls(tool: string, args: Record<string, unknown> = {}): Promise<void> {
  const result = (await agent.callTool({ name: tool, arguments: args })) as { content: Array<{ type: string; text?: string }>; isError?: boolean };
  const told = result.content.map((part) => part.text ?? '').join('');
  say(`  ${tool} ${JSON.stringify(args)}`);
  for (const line of told.split('\n')) say(`    ${result.isError === true ? '!' : '>'} ${line}`);
}

say('The agent uses the tools. ">" is a result, "!" an error result that tells the agent nothing was done.');
say();
await agentCalls('list_invoices');
await agentCalls('pay_supplier', { supplier: 'Hartmann GmbH', amount: 120 });
await agentCalls('delete_invoice', { id: 'INV-1042' });
await agentCalls('pay_supplier', { supplier: 'Nordwind Logistik', amount: 1200 });

say();
say('Ada approves the request in the product.');
say();
for (const request of await leash.approvals.list({ status: 'pending' })) {
  await leash.approvals.approve(request.id, { by: 'ada' });
  say(`  approved: ${request.summary}`);
}

say();
say('The agent calls the tool again with the same arguments, as it was told to.');
say();
await agentCalls('pay_supplier', { supplier: 'Nordwind Logistik', amount: 1200 });

say();
say('Ada switches the agent off.');
say();
await leash.grants.revoke(grant.id, { by: 'ada' });
await agentCalls('list_invoices');

say();
say('A caller without a valid token does not reach the tools at all.');
say();
const response = await fetch(server.url, {
  method: 'POST',
  headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', authorization: 'Bearer something-else' },
  body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/list' }),
});
say(`  HTTP ${response.status}`);

say();
const check = await leash.record.verify();
say(`The record: ${check.checked} entries, ${check.ok ? 'intact' : 'NOT intact'}.`);

await agent.close();
await server.close();
