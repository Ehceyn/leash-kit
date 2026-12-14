/**
 * The MCP adapter, tested against the real SDKs: a server and a client of
 * each line, joined in memory. The access token's validated content
 * (`authInfo`) is attached to each message on the way in, which is what the
 * SDK's HTTP transport does after its bearer check.
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { Client } from '@modelcontextprotocol/client';
import { InMemoryTransport, McpServer } from '@modelcontextprotocol/server';
import { Client as ClientV1 } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport as InMemoryTransportV1 } from '@modelcontextprotocol/sdk/inMemory.js';
import { McpServer as McpServerV1 } from '@modelcontextprotocol/sdk/server/mcp.js';
import * as z from 'zod';

import { LeashError } from '../src/errors.js';
import type { Leash } from '../src/leash.js';
import { guardTool, principalFromAuthInfo, toolResultFor, type GuardToolOptions } from '../src/mcp.js';
import { AGENT, FlakyStore, USER, bookkeeper, fails, setup } from './helpers.js';

/** What a token verifier hands the SDK after it has validated an access token. */
const TOKEN = { token: 'opaque', clientId: AGENT, scopes: ['books'], extra: { sub: USER } };

interface Rig {
  call: (name: string, args?: Record<string, unknown>) => Promise<{ text: string; isError: boolean; raw: any }>;
  ran: string[];
}

function textOf(result: any): { text: string; isError: boolean; raw: any } {
  const text = (result.content ?? []).map((part: any) => (part.type === 'text' ? part.text : '')).join('');
  return { text, isError: result.isError === true, raw: result };
}

/** A bookkeeping server on version 2 of the SDK, with a client connected to it. `null` for authInfo: a call without a token. */
async function version2(leash: Leash, authInfo: unknown = TOKEN, options: GuardToolOptions = {}): Promise<Rig> {
  const ran: string[] = [];
  const server = new McpServer({ name: 'books', version: '1.0.0' });
  server.registerTool(
    'list_invoices',
    { description: 'Lists the open invoices.' },
    guardTool(
      leash,
      'invoices.read',
      async () => {
        ran.push('list_invoices');
        return { content: [{ type: 'text' as const, text: 'INV-1: 120.00' }] };
      },
      options,
    ),
  );
  server.registerTool(
    'pay_supplier',
    { description: 'Pays a supplier.', inputSchema: z.object({ amount: z.number(), to: z.string() }) },
    guardTool(
      leash,
      'payments.create',
      async (input) => {
        ran.push(`pay_supplier ${input.amount} ${input.to}`);
        if (input.to === 'Closed Account') return { content: [{ type: 'text' as const, text: 'The bank refused the payment.' }], isError: true };
        if (input.to === 'Crash') throw new Error('the bank is unreachable');
        return { content: [{ type: 'text' as const, text: `Paid ${input.amount} to ${input.to}.` }] };
      },
      options,
    ),
  );
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  const send = clientSide.send.bind(clientSide);
  clientSide.send = (message, sendOptions) => send(message, authInfo === null ? sendOptions : { ...sendOptions, authInfo: authInfo as never });
  await server.connect(serverSide);
  const client = new Client({ name: 'agent', version: '1.0.0' });
  await client.connect(clientSide);
  return { ran, call: async (name, args) => textOf(await client.callTool({ name, ...(args === undefined ? {} : { arguments: args }) })) };
}

/** The same server on version 1 of the SDK. */
async function version1(leash: Leash, authInfo: unknown = TOKEN, options: GuardToolOptions = {}): Promise<Rig> {
  const ran: string[] = [];
  const server = new McpServerV1({ name: 'books', version: '1.0.0' });
  server.registerTool(
    'list_invoices',
    { description: 'Lists the open invoices.' },
    guardTool(
      leash,
      'invoices.read',
      async () => {
        ran.push('list_invoices');
        return { content: [{ type: 'text' as const, text: 'INV-1: 120.00' }] };
      },
      options,
    ),
  );
  server.registerTool(
    'pay_supplier',
    { description: 'Pays a supplier.', inputSchema: { amount: z.number(), to: z.string() } },
    guardTool(
      leash,
      'payments.create',
      async (input: { amount: number; to: string }) => {
        ran.push(`pay_supplier ${input.amount} ${input.to}`);
        if (input.to === 'Closed Account') return { content: [{ type: 'text' as const, text: 'The bank refused the payment.' }], isError: true };
        if (input.to === 'Crash') throw new Error('the bank is unreachable');
        return { content: [{ type: 'text' as const, text: `Paid ${input.amount} to ${input.to}.` }] };
      },
      options,
    ),
  );
  const [clientSide, serverSide] = InMemoryTransportV1.createLinkedPair();
  const send = clientSide.send.bind(clientSide);
  clientSide.send = (message, sendOptions) => send(message, authInfo === null ? sendOptions : { ...sendOptions, authInfo: authInfo as never });
  await server.connect(serverSide);
  const client = new ClientV1({ name: 'agent', version: '1.0.0' });
  await client.connect(clientSide);
  return { ran, call: async (name, args) => textOf(await client.callTool({ name, ...(args === undefined ? {} : { arguments: args }) })) };
}

for (const [label, connect] of [
  ['@modelcontextprotocol/server 2', version2],
  ['@modelcontextprotocol/sdk 1', version1],
] as const) {
  describe(`a guarded MCP server on ${label}`, () => {
    it('carries out what the grant allows, with and without arguments', async () => {
      const { leash, entries } = setup();
      const grant = await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash);

      assert.deepEqual(await call('list_invoices').then(({ text, isError }) => ({ text, isError })), { text: 'INV-1: 120.00', isError: false });
      assert.deepEqual(await call('pay_supplier', { amount: 120, to: 'Acme Ltd' }).then(({ text, isError }) => ({ text, isError })), {
        text: 'Paid 120 to Acme Ltd.',
        isError: false,
      });
      assert.deepEqual(ran, ['list_invoices', 'pay_supplier 120 Acme Ltd']);
      assert.deepEqual(
        (await entries()).slice(1).map((entry) => [entry.type, entry.action, entry.agent, entry.user, entry.grant, entry.input]),
        [
          ['action.allowed', 'invoices.read', AGENT, USER, grant.id, {}],
          ['action.completed', 'invoices.read', AGENT, USER, grant.id, undefined],
          ['action.allowed', 'payments.create', AGENT, USER, grant.id, { amount: 120, to: 'Acme Ltd' }],
          ['action.completed', 'payments.create', AGENT, USER, grant.id, undefined],
        ],
      );
    });

    it('refuses what the grant does not allow, and tells the agent plainly', async () => {
      const { leash, types } = setup();
      await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash);
      const result = await call('pay_supplier', { amount: 20000, to: 'Acme Ltd' });
      assert.deepEqual(
        { text: result.text, isError: result.isError },
        { text: 'Refused. Rule 4 of the grant refuses "payments.create". The action was not carried out.', isError: true },
      );
      assert.deepEqual(ran, []);
      assert.deepEqual(await types(), ['grant.created', 'action.denied']);
    });

    it('refuses an agent without a grant', async () => {
      const { leash } = setup();
      const { call, ran } = await connect(leash);
      const result = await call('list_invoices');
      assert.equal(result.text, `Refused. Agent "${AGENT}" has no grant to act for user "${USER}". The action was not carried out.`);
      assert.equal(result.isError, true);
      assert.deepEqual(ran, []);
    });

    it('holds a call that needs approval, and carries it out once after a person said yes', async () => {
      const { leash, types } = setup();
      await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash, TOKEN, { approvalUrl: (approval) => `https://books.example/approvals/${approval.id}` });
      const args = { amount: 900, to: 'Acme Ltd' };

      const held = await call('pay_supplier', args);
      const [request] = await leash.approvals.list({ status: 'pending' });
      assert.equal(held.isError, true);
      assert.equal(
        held.text,
        'Not carried out: this action needs a person\'s approval first. Rule 3 of the grant asks for a person\'s approval of "payments.create". ' +
          `Note on the rule: Payments above 500 need a person. Request ${request!.id} is waiting for a decision until 2026-12-12T09:00:00.000Z. ` +
          `A person can decide it here: https://books.example/approvals/${request!.id} ` +
          'Once it is approved, call this tool again with exactly the same arguments.',
      );
      assert.deepEqual(ran, []);

      await leash.approvals.approve(request!.id, { by: USER });
      assert.equal((await call('pay_supplier', args)).text, 'Paid 900 to Acme Ltd.');
      assert.deepEqual(ran, ['pay_supplier 900 Acme Ltd']);
      assert.equal((await call('pay_supplier', args)).isError, true, 'one approval, one payment');
      assert.deepEqual(ran, ['pay_supplier 900 Acme Ltd']);
      assert.deepEqual(await types(), [
        'grant.created',
        'approval.requested',
        'approval.approved',
        'action.allowed',
        'action.completed',
        'approval.requested',
      ]);
    });

    it('can wait for the person', async () => {
      const { leash } = setup({ notify: (approval) => void setTimeout(() => void leash.approvals.approve(approval.id, { by: USER }), 20) });
      await leash.grants.create(bookkeeper());
      const { call } = await connect(leash, TOKEN, { waitForApprovalMs: 5000 });
      assert.equal((await call('pay_supplier', { amount: 900, to: 'Acme Ltd' })).text, 'Paid 900 to Acme Ltd.');
    });

    it('stops at once when the grant is revoked', async () => {
      const { leash } = setup();
      const grant = await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash);
      assert.equal((await call('list_invoices')).isError, false);
      await leash.grants.revoke(grant.id, { by: USER });
      const result = await call('list_invoices');
      assert.equal(result.text, `Refused. The grant of agent "${AGENT}" was revoked. The action was not carried out.`);
      assert.deepEqual(ran, ['list_invoices']);
    });

    it('records a tool that reports an error, and a tool that throws', async () => {
      const { leash, entries } = setup();
      await leash.grants.create(bookkeeper());
      const { call } = await connect(leash);
      const reported = await call('pay_supplier', { amount: 50, to: 'Closed Account' });
      assert.deepEqual({ text: reported.text, isError: reported.isError }, { text: 'The bank refused the payment.', isError: true });
      const thrown = await call('pay_supplier', { amount: 50, to: 'Crash' });
      assert.equal(thrown.isError, true);
      assert.match(thrown.text, /the bank is unreachable/);
      const failed = (await entries()).filter((entry) => entry.type === 'action.failed');
      assert.deepEqual(failed.map((entry) => entry.error), ['The bank refused the payment.', 'the bank is unreachable']);
    });

    it('never reaches the guard with arguments the tool does not accept', async () => {
      const { leash, types } = setup();
      await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash);
      const outcome = await call('pay_supplier', { amount: 'a lot', to: 'Acme Ltd' }).then(
        (result) => result.isError,
        () => true,
      );
      assert.equal(outcome, true);
      assert.deepEqual(ran, []);
      assert.deepEqual(await types(), ['grant.created'], 'the SDK turned the call away before the tool was reached');
    });

    it('refuses when the caller cannot be identified', async () => {
      const { leash, errors, types } = setup();
      await leash.grants.create(bookkeeper());
      const anonymous = await connect(leash, null);
      const result = await anonymous.call('list_invoices');
      assert.equal(result.isError, true);
      assert.match(result.text, /^Refused\. The caller could not be identified: the call carries no validated access token\./);
      assert.match(result.text, /The action was not carried out\.$/);

      const noUser = await connect(leash, { token: 'opaque', clientId: AGENT, scopes: [] });
      assert.match((await noUser.call('list_invoices')).text, /^Refused\. The caller could not be identified/);
      assert.deepEqual([...anonymous.ran, ...noUser.ran], []);
      assert.deepEqual(await types(), ['grant.created']);
      assert.equal(errors.length, 2, 'the product hears about calls it could not identify');
    });

    it('refuses when the permission check cannot be completed', async () => {
      const store = new FlakyStore();
      const { leash, errors } = setup({ store });
      await leash.grants.create(bookkeeper());
      const { call, ran } = await connect(leash);
      store.before = () => {
        throw new Error('connection refused: db.internal:5432');
      };
      const result = await call('list_invoices');
      assert.deepEqual(
        { text: result.text, isError: result.isError },
        { text: 'Refused. The permission check could not be completed, so the action was not carried out. Try again later.', isError: true },
      );
      assert.deepEqual(ran, []);
      assert.ok(!result.text.includes('db.internal'), 'what went wrong inside is not told to the agent');
      assert.deepEqual(errors.map((item) => item.context), ['checking "invoices.read"']);
    });

    it('reads the agent and the person from the token as the product says', async () => {
      const { leash, entries } = setup();
      await leash.grants.create(bookkeeper({ agentId: 'agent-acting', userId: 'user-bob', tenantId: 'acme' }));
      // A token that names the acting agent (RFC 8693 "act") and carries the customer in a claim of the product's own.
      const token = { token: 'opaque', clientId: 'some-client', scopes: [], extra: { sub: 'user-bob', act: { sub: 'agent-acting' }, org: 'acme' } };
      const { call } = await connect(leash, token, { tenantClaim: 'org' });
      assert.equal((await call('list_invoices')).isError, false);
      const entry = (await entries('acme')).at(-1);
      assert.deepEqual([entry?.agent, entry?.user, entry?.tenant], ['agent-acting', 'user-bob', 'acme']);

      const custom = await connect(leash, null, { identify: () => ({ agentId: 'agent-acting', userId: 'user-bob', tenantId: 'acme' }) });
      assert.equal((await custom.call('list_invoices')).isError, false);
      const broken = await connect(leash, null, {
        identify: () => {
          throw new Error('session table is locked');
        },
      });
      const result = await broken.call('list_invoices');
      assert.equal(result.text, 'Refused. The caller could not be identified. The action was not carried out.');
      // Only what the kit says about the token is passed on. Any other error may hold what an agent must not see.
      const leaking = await connect(leash, null, {
        identify: () => {
          throw new LeashError('store', 'connection refused: db.internal:5432');
        },
      });
      assert.equal((await leaking.call('list_invoices')).text, 'Refused. The caller could not be identified. The action was not carried out.');
    });

    it('refuses a caller that "identify" did not name', async () => {
      const { leash, errors, types } = setup();
      await leash.grants.create(bookkeeper());
      const nobody = [undefined, null, {}, { agentId: AGENT }, { agentId: AGENT, userId: '' }, { agentId: 7, userId: 'user-1' }, AGENT];
      for (const answer of nobody) {
        const { call, ran } = await connect(leash, null, { identify: () => answer as never });
        const result = await call('list_invoices');
        assert.equal(result.isError, true);
        assert.equal(result.text, 'Refused. The caller could not be identified. The action was not carried out.');
        assert.deepEqual(ran, []);
      }
      assert.equal(errors.length, nobody.length, 'the product hears about each of them');
      assert.deepEqual(await types(), ['grant.created'], 'a caller nobody could name is not written into the record');
    });
  });
}

describe('the MCP adapter by itself', () => {
  it('reads a principal from the SDK\'s authInfo', async () => {
    assert.deepEqual(principalFromAuthInfo({ clientId: 'agent-1', extra: { sub: 'user-1' } }), { agentId: 'agent-1', userId: 'user-1' });
    assert.deepEqual(principalFromAuthInfo({ clientId: 'agent-1', extra: { sub: 'user-1', tenant: 't1' } }, { tenantClaim: 'tenant' }), {
      agentId: 'agent-1',
      userId: 'user-1',
      tenantId: 't1',
    });
    await fails(() => principalFromAuthInfo(undefined), 'identity', /carries no validated access token/);
    await fails(() => principalFromAuthInfo({ clientId: 'agent-1' }), 'identity');
    await fails(() => principalFromAuthInfo({ clientId: 'same', extra: { sub: 'same' } }), 'identity');
  });

  it('words a refusal and a wait for the agent', () => {
    assert.deepEqual(toolResultFor({ status: 'denied', action: 'a', code: 'not_allowed', message: 'No rule of the grant allows "a".' }), {
      content: [{ type: 'text', text: 'Refused. No rule of the grant allows "a". The action was not carried out.' }],
      isError: true,
    });
  });

  it('gives a call back when the tool asks the client for more input first', async () => {
    const { leash, types } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    let round = 0;
    const tool = guardTool(leash, 'invoices.read', async (_input: { id: number }, _context: unknown) => {
      round += 1;
      return round === 1 ? { resultType: 'input_required', inputRequests: {} } : { content: [{ type: 'text', text: 'done' }] };
    });
    const context = { http: { authInfo: TOKEN } };
    assert.deepEqual(await tool({ id: 1 }, context), { resultType: 'input_required', inputRequests: {} });
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0, 'a round that only asked a question does not count');
    await tool({ id: 1 }, context);
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 1);
    assert.deepEqual(await types(), ['grant.created', 'action.allowed', 'action.released', 'action.allowed', 'action.completed']);
  });

  it('checks the name of the action it guards, and defines nothing by itself', async () => {
    const { leash } = setup();
    guardTool(leash, 'invoices.read', async () => ({ content: [] }));
    // Guarding one tool must not make a grant for the product's other actions look like a typing mistake.
    assert.deepEqual(leash.actions, []);
    await leash.grants.create(bookkeeper());
    await fails(() => guardTool(leash, 'not a name', async () => ({})), 'invalid_request');
    // The check for typing mistakes starts when the product defines its actions.
    leash.defineAction('invoices.read');
    await fails(leash.grants.create(bookkeeper({ userId: 'user-bob', rules: [{ action: 'invoice.read', effect: 'allow' }] })), 'invalid_grant', /matches none of the actions/);
  });
});
