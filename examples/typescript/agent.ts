/**
 * Stands in for an agent: calls one tool of the bookkeeping MCP server and
 * prints what comes back. For trying mcp-server.ts without an agent at hand.
 *
 *   node agent.ts list_invoices
 *   node agent.ts pay_supplier '{"supplier":"Nordwind Logistik","amount":1200}'
 */
import { Client, StreamableHTTPClientTransport } from '@modelcontextprotocol/client';

const [tool, json = '{}'] = process.argv.slice(2);
if (tool === undefined) {
  console.log("Usage: node agent.ts <tool> ['<arguments as JSON>']\nTools: list_invoices, pay_supplier, delete_invoice");
  process.exit(2);
}

const url = new URL(process.env.BOOKS_URL ?? 'http://127.0.0.1:3000/mcp');
const agent = new Client({ name: 'bookkeeping-assistant', version: '1.0.0' });
await agent.connect(new StreamableHTTPClientTransport(url, { authProvider: { token: async () => 'token-of-the-assistant' } }));

const result = (await agent.callTool({ name: tool, arguments: JSON.parse(json) as Record<string, unknown> })) as {
  content: Array<{ type: string; text?: string }>;
  isError?: boolean;
};
console.log(result.content.map((part) => part.text ?? '').join(''));
await agent.close();
process.exitCode = result.isError === true ? 1 : 0;
