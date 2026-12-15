// The TypeScript half of the cross-language tests. Run by test_cross_language.py:
//
//   node node_side.mjs <folder of the built library> <command> <database> <data.json> <export file>
//
// It does to a database what the Python half does, and prints what it found as JSON.
// The database is a SQLite file, or the address of a PostgreSQL server.
import { readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [dist, command, database, dataFile, exportFile] = process.argv.slice(2);
const { Leash, callDigest } = await import(pathToFileURL(join(dist, 'index.js')).href);

async function open(address) {
  if (/^postgres(ql)?:\/\//.test(address)) {
    const { PostgresStore } = await import(pathToFileURL(join(dist, 'stores', 'postgres.js')).href);
    // The library does not need the pg package: a product brings its own. The TypeScript project has it for its tests.
    const pg = createRequire(join(dist, '..', 'package.json'))('pg');
    const pool = new pg.Pool({ connectionString: address, max: 4 });
    const store = new PostgresStore(pool);
    await store.setup();
    return { store, close: () => pool.end() };
  }
  const { SqliteStore } = await import(pathToFileURL(join(dist, 'stores', 'sqlite.js')).href);
  const store = new SqliteStore(address);
  return { store, close: () => store.close() };
}

const data = JSON.parse(readFileSync(dataFile, 'utf8'));
const { store, close } = await open(database);
const leash = new Leash({ store, recordKey: data.key });
const tenantId = data.grant.tenantId;
const who = { agentId: data.grant.agentId, userId: data.grant.userId, tenantId };

async function calls(list) {
  const results = [];
  for (const call of list) {
    const decision = await leash.authorize({ principal: who, action: call.action, input: call.input });
    if (decision.status === 'allowed') await decision.complete();
    results.push({
      status: decision.status,
      code: decision.code ?? null,
      approval: decision.approvalId ?? decision.approval?.id ?? null,
    });
  }
  return results;
}

async function state(results) {
  const [grant] = await leash.grants.list({ tenantId });
  let text = '';
  for await (const line of leash.record.export({ tenantId })) text += line;
  writeFileSync(exportFile, text);
  return {
    results,
    grant,
    usage: await leash.grants.usage(grant.id),
    approvals: await leash.approvals.list({ tenantId }),
    checkpoint: await leash.record.checkpoint({ tenantId }),
    verify: await leash.record.verify({ tenantId, ...(data.expect ? { expect: data.expect } : {}) }),
    digests: [...data.first, ...data.second].map((call) => callDigest(call.action, call.input ?? {}, call.input ?? {})),
  };
}

let out;
if (command === 'start') {
  await leash.grants.create(data.grant, { by: data.by });
  out = await state(await calls(data.first));
} else if (command === 'continue') {
  const [request] = await leash.approvals.list({ tenantId, status: 'pending' });
  await leash.approvals.approve(request.id, { by: data.grant.userId, note: data.note });
  out = await state(await calls(data.second));
} else if (command === 'look') {
  out = await state([]);
} else if (command === 'work') {
  let count = 0;
  for (let n = 0; n < data.rounds; n++) {
    const decision = await leash.authorize({ principal: who, action: 'invoices.read', input: { n, by: 'node' } });
    if (decision.status === 'allowed') {
      await decision.complete();
      count += 1;
    }
  }
  out = { count };
} else {
  throw new Error(`unknown command ${command}`);
}
await close();
process.stdout.write(JSON.stringify(out));
