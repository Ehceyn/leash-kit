/**
 * The four things the kit does, start to finish, in one file: a grant with
 * limits, a risky action that waits for a person, the record, and the off
 * switch.
 *
 * There is no agent and no network here. The calls an agent would make are
 * written out by hand, so that what the kit answers is easy to follow.
 *
 *   node walkthrough.ts
 *   node walkthrough.ts record.jsonl    also writes the record to a file, to try "leash-kit verify" on
 */
import { writeFileSync } from 'node:fs';

import { Leash, MemoryStore, canonicalize, toJson, verifyEntries, type Principal, type VerifyResult } from 'leash-kit';

// ------------------------------------------------------------ the product

/** A pretend bookkeeping product. Its real work is two lines long. */
const openInvoices = ['INV-1042', 'INV-1043', 'INV-1044'];
const payments: Array<{ supplier: string; amount: number }> = [];

const leash = new Leash({ store: new MemoryStore() });

// Telling the kit which actions exist lets it refuse a grant with a misspelt action name.
leash.defineAction('invoices.read');
leash.defineAction('invoices.delete');
leash.defineAction('transactions.categorise');
leash.defineAction('payments.create', {
  // The call in words, for the person who is asked to approve it.
  describe: (input: { supplier: string; amount: number }) => `Pay ${input.amount} EUR to ${input.supplier}`,
});

// ------------------------------------------------------------- the grant

const say = (text = '') => console.log(text);
const short = (id: string) => id.slice(0, 11);

/** The agent, and the person it works for. In a real product both come from the agent's access token. */
const assistant: Principal = { agentId: 'books-assistant', userId: 'ada' };

say('Ada lets her bookkeeping assistant work in her books, with limits.');
say();

const grant = await leash.grants.create({
  ...assistant,
  label: 'Bookkeeping assistant',
  rules: [
    { action: ['invoices.read', 'transactions.categorise'], effect: 'allow' },
    { action: 'payments.create', effect: 'allow' },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    { action: 'invoices.delete', effect: 'deny', note: 'Agents never delete invoices.' },
  ],
  limits: [
    { max: 50, per: 'day' },
    { action: 'payments.create', max: 3000, per: 'day', sum: 'amount' },
  ],
});

say(`  Grant ${short(grant.id)} for agent "${grant.agentId}", acting for "${grant.userId}":`);
for (const [index, rule] of grant.rules.entries()) {
  const when = (rule.when ?? []).map((c) => ` when ${c.arg} ${c.op} ${c.value}`).join('');
  say(`    rule ${index + 1}: ${rule.effect.padEnd(8)}${rule.action.join(', ')}${when}`);
}
for (const usage of await leash.grants.usage(grant.id)) say(`    limit ${usage.limit}: ${usage.description}`);

// ------------------------------------------------------------- the agent

/** One call by the agent: checked by the kit, carried out only if the kit lets it through. */
async function agentCalls(action: string, input: Record<string, unknown>, work: () => string): Promise<void> {
  say(`  ${action} ${canonicalize(toJson(input))}`);
  const result = await leash.run({ principal: assistant, action, input }, work);
  if (result.status === 'done') say(`    -> done: ${result.value}`);
  else if (result.status === 'pending') say(`    -> waiting for a person (request ${short(result.approval.id)})`);
  else say(`    -> refused (${result.code}): ${result.message}`);
}

const pay = (supplier: string, amount: number) =>
  agentCalls('payments.create', { supplier, amount }, () => {
    payments.push({ supplier, amount });
    return `paid ${amount} to ${supplier}`;
  });

say();
say('The agent goes to work.');
say();
await agentCalls('invoices.read', {}, () => `${openInvoices.length} open invoices`);
await agentCalls('invoices.delete', { id: 'INV-1042' }, () => 'deleted');
await pay('Hartmann GmbH', 120);
await pay('Nordwind Logistik', 1200);

// ------------------------------------------------------------ the person

say();
say('Ada is asked, and says yes.');
say();
for (const request of await leash.approvals.list({ status: 'pending' })) {
  say(`  Request ${short(request.id)} from "${request.agentId}": ${request.summary}`);
  await leash.approvals.approve(request.id, { by: 'ada', note: 'Agreed with Nordwind on the phone.' });
  say('  approved by ada');
}

say();
say('The agent sends the same call again. The approval is good for one payment.');
say();
await pay('Nordwind Logistik', 1200);
await pay('Nordwind Logistik', 1200);

say();
say('One more payment would take the day over its cap of 3000. Nobody is asked to approve it.');
say();
await pay('Hartmann GmbH', 1900);
say();
for (const usage of await leash.grants.usage(grant.id)) say(`  limit ${usage.limit}: used ${usage.used} of ${usage.max}`);
say(`  Payments made: ${payments.map((p) => p.amount).join(' + ')}`);

// --------------------------------------------------------- the off switch

say();
say('Ada switches the agent off. Her own account is untouched.');
say();
const revoked = await leash.grants.revoke(grant.id, { by: 'ada', reason: 'Reviewing what it did.' });
say(`  Grant ${short(revoked.id)} is ${revoked.status}.`);
await agentCalls('invoices.read', {}, () => `${openInvoices.length} open invoices`);

// -------------------------------------------------------------- the record

say();
say('Everything that happened is on record.');
say();
for (const entry of await leash.record.read()) {
  const what = entry.action ?? '';
  const who = entry.by === undefined ? '' : `by ${entry.by}`;
  const why = entry.reason === undefined ? '' : entry.reason.code;
  say(`  ${String(entry.seq).padStart(2)}  ${entry.type.padEnd(19)} ${[what, who, why].filter((part) => part !== '').join('  ')}`);
}

const report = (result: VerifyResult) =>
  result.ok ? `intact, ${result.checked} entries` : `NOT intact: ${result.problems.map((p) => (p.seq === 0 ? p.problem : `entry ${p.seq}: ${p.problem}`)).join('; ')}`;

say();
say(`  Checked: ${report(await leash.record.verify())}`);
const checkpoint = (await leash.record.checkpoint())!;
say(`  Checkpoint: position ${checkpoint.seq}, hash ${checkpoint.hash.slice(0, 16)}...`);

// The record as an auditor would receive it: one entry per line.
const lines: string[] = [];
for await (const line of leash.record.export()) lines.push(line);
const read = (text: string[]) => text.map((line) => JSON.parse(line) as unknown);
const file = process.argv[2];
if (file !== undefined) writeFileSync(file, lines.join(''));

say();
say('Someone edits the exported file: the payment of 1200 becomes 12.');
say();
const at = lines.findIndex((line) => line.includes('"type":"action.allowed"') && line.includes('"amount":1200'));
const edited = lines.map((line, index) => (index === at ? line.replace('"amount":1200', '"amount":12') : line));
say(`  Checked: ${report(verifyEntries(read(edited)))}`);

say();
say('Someone cuts the last three entries off instead.');
say();
const cut = lines.slice(0, -3);
say(`  Checked without the checkpoint: ${report(verifyEntries(read(cut)))}`);
say(`  Checked with the checkpoint:    ${report(verifyEntries(read(cut), { expect: checkpoint }))}`);
