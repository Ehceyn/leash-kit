/**
 * Every call that docs/guide.md and the READMEs show, run once, so that the
 * documentation cannot name an option that does not exist. It prints nothing
 * but "ok"; `tsc` checks the types, and running it checks the behaviour.
 *
 *   node guide-check.ts
 */
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';

import pg from 'pg';

import { Leash, LeashError, MemoryStore, NotJsonError, httpAnswerFor, principalFromClaims, toJson, verifyEntries, type Approval, type Principal, type RecordEntry } from 'leash-kit';
import { guardTool, principalFromAuthInfo, toolResultFor } from 'leash-kit/mcp';
import { POSTGRES_SCHEMA, PostgresStore } from 'leash-kit/postgres';
import { SqliteStore } from 'leash-kit/sqlite';
import { checkStore } from 'leash-kit/testing';

// ----------------------------------------------------------- setting up

const asked: Approval[] = [];
const seen: RecordEntry[] = [];
const problems: string[] = [];
const invoicesInDb: Record<string, { amount: number; supplier: string }> = { 'INV-1043': { amount: 1200, supplier: 'Nordwind Logistik' } };

const leash = new Leash({
  store: new MemoryStore(),
  recordKey: 'a secret of at least sixteen bytes',
  approvalTtlSeconds: 4 * 3600,
  notify: (approval) => void asked.push(approval),
  onRecord: (entry) => void seen.push(entry),
  onError: (error, context) => void problems.push(`${context}: ${String(error)}`),
});

leash.defineAction('invoices.read', { title: 'Read invoices' });
leash.defineAction('invoices.pay', {
  title: 'Pay an invoice',
  // What the rules may look at: the input, plus facts the input does not carry.
  args: async (input: { invoiceId: string }) => ({ ...input, amount: invoicesInDb[input.invoiceId]?.amount }),
  describe: (input: { invoiceId: string }, args) => `Pay invoice ${input.invoiceId} (${String(args.amount)} EUR)`,
});
leash.defineAction('employees.update', {
  // What the kit keeps of the input, in the record and in approval requests.
  redact: (input) => ({ ...(input as Record<string, unknown>), iban: '(left out)' }),
});

// ---------------------------------------------------------------- grants

const who: Principal = { agentId: 'books-assistant', userId: 'ada', tenantId: 'acme' };
const grant = await leash.grants.create(
  {
    ...who,
    label: 'Bookkeeping assistant',
    rules: [
      { action: 'invoices.read', effect: 'allow' },
      { action: 'invoices.pay', effect: 'allow' },
      { action: 'invoices.pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
      { action: 'employees.*', effect: 'allow' },
    ],
    limits: [
      { max: 100, per: 'day' },
      { action: 'invoices.pay', max: 3000, per: 'day', sum: 'amount' },
    ],
    expiresAt: new Date(Date.now() + 30 * 86400 * 1000),
  },
  { by: 'ada' },
);
assert.equal((await leash.grants.get(grant.id))?.id, grant.id);
assert.equal((await leash.grants.find(who))?.id, grant.id);
assert.equal((await leash.grants.list({ tenantId: 'acme', status: 'active' })).length, 1);
await assert.rejects(leash.grants.create({ ...who, rules: [{ action: 'invoices.raed', effect: 'allow' }] }), (error: unknown) => error instanceof LeashError && error.code === 'invalid_grant');

// ------------------------------------------------------------- the guard

const paid: string[] = [];
const first = await leash.run({ principal: who, action: 'invoices.pay', input: { invoiceId: 'INV-1043' } }, () => {
  paid.push('INV-1043');
  return 'paid';
});
assert.equal(first.status, 'pending');
assert.equal(asked.length, 1);
assert.equal(asked[0]?.summary, 'Pay invoice INV-1043 (1200 EUR)');

// --------------------------------------------------------------- approvals

const waiting = await leash.approvals.list({ tenantId: 'acme', status: 'pending' });
assert.equal(waiting.length, 1);
assert.equal((await leash.approvals.get(waiting[0]!.id))?.status, 'pending');
await leash.approvals.approve(waiting[0]!.id, { by: 'ada', note: 'Agreed on the phone.' });
const second = await leash.run({ principal: who, action: 'invoices.pay', input: { invoiceId: 'INV-1043' } }, () => {
  paid.push('INV-1043');
  return 'paid';
});
assert.equal(second.status, 'done');
assert.deepEqual(paid, ['INV-1043']);

// Waiting for the person inside the call.
const third = leash.run({ principal: who, action: 'invoices.pay', input: { invoiceId: 'INV-1043' }, waitForApprovalMs: 5000 }, () => 'paid again');
while ((await leash.approvals.list({ status: 'pending' })).length === 0) await new Promise((resolve) => setTimeout(resolve, 10));
const again = (await leash.approvals.list({ status: 'pending' }))[0]!;
await leash.approvals.reject(again.id, { by: 'ada', note: 'Already paid.' });
const refused = await third;
assert.equal(refused.status, 'denied');
assert.equal(refused.status === 'denied' && refused.code, 'approval_rejected');

// ------------------------------------------- authorize, for work that is not one function

const decision = await leash.authorize({ principal: who, action: 'invoices.read', input: {} });
assert.equal(decision.status, 'allowed');
if (decision.status === 'allowed') await decision.complete();
const other = await leash.authorize({ principal: who, action: 'invoices.read', input: { page: 2 } });
if (other.status === 'allowed') await other.release();
const failing = await leash.authorize({ principal: who, action: 'invoices.read', input: { page: 3 } });
if (failing.status === 'allowed') await failing.fail(new Error('the database timed out'));

// Reading the handler's result: not every return value means "done".
const outcome = await leash.run({ principal: who, action: 'invoices.read', input: { page: 4 } }, () => ({ ok: false, why: 'nothing there' }), {
  outcome: (value) => (value.ok ? 'completed' : { failed: value.why }),
});
assert.equal(outcome.status, 'done');

// Redaction: the record keeps what `redact` returned.
await leash.run({ principal: who, action: 'employees.update', input: { id: 7, iban: 'DE02120300000000202051' } }, () => 'updated');
const kept = (await leash.record.read({ tenantId: 'acme', types: ['action.allowed'] })).at(-1);
assert.deepEqual(kept?.input, { id: 7, iban: '(left out)' });

// --------------------------------------------------------- HTTP and MCP

const denied = await leash.authorize({ principal: who, action: 'invoices.delete', input: {} });
assert.equal(denied.status, 'denied');
if (denied.status === 'denied') {
  assert.equal(httpAnswerFor(denied).status, 403);
  assert.equal(toolResultFor(denied).isError, true);
}
assert.deepEqual(principalFromClaims({ sub: 'ada', client_id: 'books-assistant', org_id: 'acme' }, { tenantClaim: 'org_id' }), who);
assert.deepEqual(principalFromClaims({ uid: 'ada', cid: 'books-assistant' }, { userClaim: 'uid', agentClaim: 'cid' }), { agentId: 'books-assistant', userId: 'ada' });
assert.deepEqual(principalFromClaims({ sub: 'ada', azp: 'gateway', act: { sub: 'books-assistant' } }), { agentId: 'books-assistant', userId: 'ada' });
assert.deepEqual(principalFromAuthInfo({ clientId: 'books-assistant', extra: { sub: 'ada', org_id: 'acme' } }, { tenantClaim: 'org_id' }), who);

const tool = guardTool(leash, 'invoices.read', async (_input: { page: number }, _context: unknown) => ({ content: [{ type: 'text' as const, text: 'page' }] }), {
  // Your own way of knowing who is calling, when there is no access token to read.
  identify: () => who,
  waitForApprovalMs: 0,
  approvalUrl: (approval) => `https://books.example/approvals/${approval.id}`,
});
assert.deepEqual(await tool({ page: 5 }, {}), { content: [{ type: 'text', text: 'page' }] });

// ----------------------------------------------------------- the grant, later

const usage = await leash.grants.usage(grant.id);
assert.equal(usage[1]?.used, 1200);
await leash.grants.update(grant.id, { limits: [{ max: 200, per: 'day' }], label: null, expiresAt: null }, { by: 'ada' });
await leash.grants.suspend(grant.id, { by: 'ada', reason: 'On holiday.' });
assert.equal((await leash.authorize({ principal: who, action: 'invoices.read' })).status, 'denied');
await leash.grants.resume(grant.id, { by: 'ada' });
assert.equal((await leash.grants.revokeAgent('books-assistant', { by: 'security@books.example', reason: 'Incident 42.', tenantId: 'acme' })).length, 1);
await assert.rejects(leash.grants.revoke('gr_unknown', { by: 'ada' }), (error: unknown) => error instanceof LeashError && error.code === 'not_found');

// ------------------------------------------------------------ the record

assert.deepEqual(await leash.record.tenants(), ['acme']);
const entries = await leash.record.read({ tenantId: 'acme', agentId: 'books-assistant', since: new Date(Date.now() - 3600_000), limit: 500 });
assert.ok(entries.length > 10);
assert.equal(seen.length, (await leash.record.read({ tenantId: 'acme' })).length);
const checkpoint = (await leash.record.checkpoint({ tenantId: 'acme' }))!;
assert.equal((await leash.record.verify({ tenantId: 'acme', expect: checkpoint })).ok, true);
const lines: string[] = [];
for await (const line of leash.record.export({ tenantId: 'acme' })) lines.push(line);
const parsed = lines.map((line) => JSON.parse(line) as unknown);
assert.equal(verifyEntries(parsed, { key: 'a secret of at least sixteen bytes', expect: checkpoint }).ok, true);
assert.equal(verifyEntries(parsed).ok, false); // signed entries cannot be checked without the key
let count = 0;
for await (const _entry of leash.record.entries({ tenantId: 'acme', types: ['action.denied'] })) count += 1;
assert.ok(count >= 2);
let limited = 0;
for await (const _entry of leash.record.entries({ tenantId: 'acme', limit: 3 })) limited += 1;
assert.equal(limited, 3);

// ------------------------------------------------- the README, in its own order

// A tool is guarded, and then a grant is given that names other actions too.
const fresh = new Leash({ store: new MemoryStore() });
guardTool(fresh, 'payments.create', async (_input: { supplier: string; amount: number }, _context: unknown) => ({ content: [] }));
await fresh.grants.create({
  agentId: 'books-assistant',
  userId: 'ada',
  rules: [
    { action: 'invoices.read', effect: 'allow' },
    { action: 'payments.create', effect: 'allow' },
    { action: 'invoices.delete', effect: 'deny', note: 'Agents never delete invoices.' },
  ],
});

// A whole number that JSON does not hold exactly is refused, not rounded.
assert.equal(toJson(2n ** 53n), 2 ** 53);
assert.throws(() => toJson(2n ** 53n + 1n), NotJsonError);

// ---------------------------------------------------------------- stores

await checkStore(() => new MemoryStore());
await checkStore(() => new SqliteStore(':memory:', { busyTimeoutMs: 1000 }));

// The store on PostgreSQL needs a server. Give its address in LEASH_KIT_POSTGRES_URL. Without it
// this part is left out, unless LEASH_KIT_REQUIRE_POSTGRES is set: then its absence is an error.
const databaseUrl = process.env.LEASH_KIT_POSTGRES_URL;
if (databaseUrl === undefined) {
  if (process.env.LEASH_KIT_REQUIRE_POSTGRES) throw new Error('LEASH_KIT_REQUIRE_POSTGRES is set, and LEASH_KIT_POSTGRES_URL is not');
} else {
  // It works in a schema of its own, which is dropped afterwards.
  const schema = `leash_guide_${randomBytes(6).toString('hex')}`;
  const owner = new pg.Pool({ connectionString: databaseUrl, max: 1 });
  await owner.query(`CREATE SCHEMA ${schema}`);
  const pool = new pg.Pool({ connectionString: databaseUrl, options: `-c search_path=${schema}` });
  try {
    const store = new PostgresStore(pool);
    await store.setup(); // creates the tables if they are not there yet
    await store.setup();
    // In migrations: the same tables, as text. Applying it again changes nothing.
    await pool.query(POSTGRES_SCHEMA);

    const onPostgres = new Leash({ store });
    const reader: Principal = { agentId: 'books-assistant', userId: 'ada' };
    await onPostgres.grants.create({ ...reader, rules: [{ action: 'invoices.read', effect: 'allow' }], limits: [{ max: 1, per: 'grant' }] });
    const read = await onPostgres.run({ principal: reader, action: 'invoices.read', input: {} }, () => 'read');
    assert.equal(read.status, 'done');
    const again = await onPostgres.authorize({ principal: reader, action: 'invoices.read', input: {} });
    assert.equal(again.status, 'denied');
    assert.equal((await onPostgres.record.verify()).ok, true);
  } finally {
    await pool.end();
    await owner.query(`DROP SCHEMA ${schema} CASCADE`);
    await owner.end();
  }
}

assert.deepEqual(problems, []);
console.log('ok');
