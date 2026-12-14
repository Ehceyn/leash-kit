/**
 * A pretend bookkeeping product with an MCP server for agents.
 *
 * Everything the kit adds is marked "leash-kit". The rest is what an MCP
 * server looks like without it.
 */
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';

import { localhostHostValidation, toNodeHandler } from '@modelcontextprotocol/node';
import { McpServer, OAuthError, OAuthErrorCode, createMcpHandler, requireBearerAuth, type AuthInfo, type OAuthTokenVerifier } from '@modelcontextprotocol/server';
import { Leash, type GrantInput, type Store } from 'leash-kit';
import { guardTool } from 'leash-kit/mcp';
import * as z from 'zod';

// ------------------------------------------------------------ the product

const invoices = [
  { id: 'INV-1042', supplier: 'Hartmann GmbH', amount: 120 },
  { id: 'INV-1043', supplier: 'Nordwind Logistik', amount: 1200 },
  { id: 'INV-1044', supplier: 'Hartmann GmbH', amount: 1900 },
];

const text = (value: string) => ({ content: [{ type: 'text' as const, text: value }] });
const money = (amount: number) => `${amount.toFixed(2)} EUR`;

// ---------------------------------------------------------------- the kit

/** leash-kit: one Leash for the product, on the store the product chooses. */
export function createLeash(store: Store): Leash {
  const leash = new Leash({
    store,
    // Tell the person that something waits for them: an e-mail, a push message, a badge.
    notify: (approval) => console.error(`[books] ${approval.userId} is asked to approve: ${approval.summary ?? approval.action}`),
  });
  leash.defineAction('invoices.read', { title: 'Read invoices' });
  leash.defineAction('invoices.delete', { title: 'Delete an invoice' });
  leash.defineAction('payments.create', {
    title: 'Pay a supplier',
    describe: (input: { supplier: string; amount: number }) => `Pay ${money(input.amount)} to ${input.supplier}`,
  });
  return leash;
}

/** What Ada lets her bookkeeping assistant do. In a real product this comes from a settings screen. */
export const assistantGrant: GrantInput = {
  agentId: 'books-assistant',
  userId: 'ada',
  label: 'Bookkeeping assistant',
  rules: [
    { action: 'invoices.read', effect: 'allow' },
    { action: 'payments.create', effect: 'allow' },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    { action: 'invoices.delete', effect: 'deny', note: 'Agents never delete invoices.' },
  ],
  limits: [
    { max: 50, per: 'day' },
    { action: 'payments.create', max: 3000, per: 'day', sum: 'amount' },
  ],
};

// --------------------------------------------------------- the MCP server

/** Where a person decides a request. The agent is given this address to show to its user. */
const approvalUrl = (approval: { id: string }) => `https://books.example/approvals/${approval.id}`;

/** The MCP server. Each tool's handler is wrapped in `guardTool`, and that is the whole integration. */
export function buildServer(leash: Leash): McpServer {
  const server = new McpServer({ name: 'books', version: '1.0.0' });

  server.registerTool(
    'list_invoices',
    { description: 'Lists the open invoices.' },
    // leash-kit: "invoices.read" is the name this action has in grants.
    guardTool(leash, 'invoices.read', async () => text(invoices.map((i) => `${i.id}: ${money(i.amount)} to ${i.supplier}`).join('\n'))),
  );

  server.registerTool(
    'pay_supplier',
    { description: 'Pays a supplier.', inputSchema: z.object({ supplier: z.string(), amount: z.number().positive() }) },
    guardTool(leash, 'payments.create', async ({ supplier, amount }) => text(`Paid ${money(amount)} to ${supplier}.`), { approvalUrl }),
  );

  server.registerTool(
    'delete_invoice',
    { description: 'Deletes an invoice.', inputSchema: z.object({ id: z.string() }) },
    guardTool(leash, 'invoices.delete', async ({ id }) => text(`Deleted ${id}.`)),
  );

  return server;
}

// ------------------------------------------------------------------ login

/**
 * Stands in for your login system. A real verifier checks the token's
 * signature, or asks the login system about it, and returns what the token
 * says. The kit reads two things from the result: the agent (`clientId`) and
 * the person (`sub`).
 */
export const demoTokens: OAuthTokenVerifier = {
  async verifyAccessToken(token: string): Promise<AuthInfo> {
    if (token !== 'token-of-the-assistant') throw new OAuthError(OAuthErrorCode.InvalidToken, 'Unknown token.');
    return {
      token,
      clientId: 'books-assistant',
      scopes: ['books'],
      expiresAt: Math.floor(Date.now() / 1000) + 3600,
      extra: { sub: 'ada' },
    };
  },
};

// ------------------------------------------------------------------- HTTP

/** Serves the MCP server at http://127.0.0.1:<port>/mcp, behind bearer authentication. */
export async function listen(leash: Leash, port: number): Promise<{ url: string; close: () => Promise<void> }> {
  const mcp = createMcpHandler(() => buildServer(leash));
  const authenticated = requireBearerAuth({ verifier: demoTokens });
  const handle = toNodeHandler({
    fetch: async (request: Request) => {
      const auth = await authenticated(request);
      // The validated token goes to the tools as `authInfo`, where the guard reads who is calling.
      return auth instanceof Response ? auth : mcp.fetch(request, { authInfo: auth });
    },
  });
  const fromThisMachine = localhostHostValidation();
  const web = createServer((req, res) => {
    if (!fromThisMachine(req, res)) return;
    if (new URL(req.url ?? '/', 'http://localhost').pathname !== '/mcp') {
      res.writeHead(404).end();
      return;
    }
    void handle(req, res);
  });
  await new Promise<void>((resolve) => web.listen(port, '127.0.0.1', resolve));
  return {
    url: `http://127.0.0.1:${(web.address() as AddressInfo).port}/mcp`,
    close: async () => {
      await mcp.close();
      await new Promise((resolve) => web.close(resolve));
    },
  };
}
