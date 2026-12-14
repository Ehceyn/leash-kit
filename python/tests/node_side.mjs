// The TypeScript half of the cross-language tests. Run by test_cross_language.py:
//
//   node node_side.mjs <folder of the built library> <command> <database> <data.json> <export file>
//
// It does to a SQLite file what the Python half does, and prints what it found as JSON.
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [dist, command, dbFile, dataFile, exportFile] = process.argv.slice(2);
const { Leash, callDigest } = await import(pathToFileURL(join(dist, 'index.js')).href);
const { SqliteStore } = await import(pathToFileURL(join(dist, 'stores', 'sqlite.js')).href);

const data = JSON.parse(readFileSync(dataFile, 'utf8'));
const store = new SqliteStore(dbFile);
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
store.close();
process.stdout.write(JSON.stringify(out));
