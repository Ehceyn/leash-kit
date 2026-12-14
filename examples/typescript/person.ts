/**
 * Ada's side of the bookkeeping product, as a command line: give the grant,
 * decide requests, switch the agent off, read the record.
 *
 * In a real product these are screens, behind the person's own login. They
 * must never be reachable with an agent's token: an agent that can approve
 * its own requests is not limited by them.
 *
 *   node person.ts <command>
 */
import { writeFileSync } from 'node:fs';

import { LeashError } from 'leash-kit';
import { SqliteStore } from 'leash-kit/sqlite';

import { assistantGrant, createLeash } from './books.ts';

const USAGE = `Usage: node person.ts <command>

  grant                 give the assistant its grant
  requests              what waits for a decision
  approve <request id>  say yes to a request
  reject <request id>   say no to a request
  usage                 how much of the limits is used
  off                   revoke the grant: the off switch
  record                print the record
  export <file>         write the record to a file, to check with "npx leash-kit verify <file>"
`;

const store = new SqliteStore(process.env.BOOKS_DB ?? 'books.db');
const leash = createLeash(store);
const who = { agentId: assistantGrant.agentId, userId: assistantGrant.userId };
const [command, argument] = process.argv.slice(2);

async function currentGrant() {
  const grant = await leash.grants.find(who);
  if (grant === undefined) throw new LeashError('not_found', 'The assistant has no grant yet. Run: node person.ts grant');
  return grant;
}

try {
  if (command === 'grant') {
    const grant = await leash.grants.create(assistantGrant);
    console.log(`Grant ${grant.id} given to "${grant.agentId}", acting for "${grant.userId}".`);
  } else if (command === 'requests') {
    const requests = await leash.approvals.list({ status: 'pending' });
    if (requests.length === 0) console.log('Nothing waits for a decision.');
    for (const request of requests) console.log(`${request.id}  ${request.summary ?? request.action}  (until ${request.expiresAt})`);
  } else if ((command === 'approve' || command === 'reject') && argument !== undefined) {
    const decided = await leash.approvals[command](argument, { by: who.userId });
    console.log(`Request ${decided.id} is ${decided.status}.`);
  } else if (command === 'usage') {
    for (const usage of await leash.grants.usage((await currentGrant()).id)) console.log(`${usage.description}: used ${usage.used}, ${usage.remaining} left`);
  } else if (command === 'off') {
    const grant = await leash.grants.revoke((await currentGrant()).id, { by: who.userId, reason: 'Switched off from the command line.' });
    console.log(`Grant ${grant.id} is ${grant.status}. The assistant's next call will be refused.`);
  } else if (command === 'record') {
    for (const entry of await leash.record.read()) {
      console.log(`${String(entry.seq).padStart(3)}  ${entry.time}  ${entry.type.padEnd(19)} ${entry.action ?? ''} ${entry.reason?.code ?? ''}`.trimEnd());
    }
    const check = await leash.record.verify();
    console.log(check.ok ? `Intact: ${check.checked} entries.` : `NOT intact: ${check.problems.map((p) => p.problem).join('; ')}`);
  } else if (command === 'export' && argument !== undefined) {
    let lines = '';
    for await (const line of leash.record.export()) lines += line;
    writeFileSync(argument, lines);
    const checkpoint = await leash.record.checkpoint();
    console.log(`Wrote ${argument}.`);
    if (checkpoint !== undefined) console.log(`Checkpoint: ${checkpoint.seq}:${checkpoint.hash}`);
  } else {
    console.log(USAGE);
    process.exitCode = 2;
  }
} catch (error) {
  // What the kit refuses on purpose comes with a message meant to be read.
  if (!(error instanceof LeashError)) throw error;
  console.error(error.message);
  process.exitCode = 1;
} finally {
  store.close();
}
