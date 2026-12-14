/** The parts at the edge of the kit: reading who is calling, answering over HTTP, and the command line. */
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, describe, it } from 'node:test';

import { main } from '../src/cli.js';
import { httpAnswerFor } from '../src/http.js';
import { principalFromClaims } from '../src/identity.js';
import * as api from '../src/index.js';
import type { Pending } from '../src/types.js';
import { WHO, bookkeeper, fails, setup } from './helpers.js';

describe('reading who is calling from token claims', () => {
  it('takes the person from sub and the agent from the client the token was issued to', () => {
    assert.deepEqual(principalFromClaims({ sub: 'user-1', client_id: 'agent-1' }), { agentId: 'agent-1', userId: 'user-1' });
    assert.deepEqual(principalFromClaims({ sub: 'user-1', azp: 'agent-1' }), { agentId: 'agent-1', userId: 'user-1' });
    assert.deepEqual(principalFromClaims({ sub: 'user-1', client_id: 'agent-1', azp: 'other' }), { agentId: 'agent-1', userId: 'user-1' });
  });

  it('prefers the actor named by a delegation token', () => {
    assert.deepEqual(principalFromClaims({ sub: 'user-1', client_id: 'gateway', act: { sub: 'agent-7' } }), { agentId: 'agent-7', userId: 'user-1' });
    // The outermost actor is the one acting now; actors nested inside it acted earlier.
    assert.deepEqual(principalFromClaims({ sub: 'user-1', act: { sub: 'agent-7', act: { sub: 'agent-1' } } }), { agentId: 'agent-7', userId: 'user-1' });
    assert.deepEqual(principalFromClaims({ sub: 'user-1', client_id: 'agent-1', act: 'not an object' }), { agentId: 'agent-1', userId: 'user-1' });
  });

  it('reads the customer account and other claims the product names', () => {
    assert.deepEqual(principalFromClaims({ sub: 'user-1', client_id: 'agent-1', org_id: 'acme' }, { tenantClaim: 'org_id' }), {
      agentId: 'agent-1',
      userId: 'user-1',
      tenantId: 'acme',
    });
    assert.deepEqual(principalFromClaims({ uid: 'user-1', agent: 'agent-1', sub: 'x', client_id: 'y' }, { userClaim: 'uid', agentClaim: 'agent' }), {
      agentId: 'agent-1',
      userId: 'user-1',
    });
  });

  it('refuses to guess when a part is missing', async () => {
    await fails(() => principalFromClaims({ client_id: 'agent-1' }), 'identity', /no "sub" claim naming the person/);
    await fails(() => principalFromClaims({ sub: '', client_id: 'agent-1' }), 'identity', /no "sub" claim/);
    await fails(() => principalFromClaims({ sub: 42, client_id: 'agent-1' }), 'identity', /no "sub" claim/);
    await fails(() => principalFromClaims({ sub: 'user-1' }), 'identity', /names no agent/);
    await fails(() => principalFromClaims({ sub: 'user-1', client_id: 'agent-1' }, { agentClaim: 'agent' }), 'identity', /no "agent" claim naming the agent/);
    await fails(() => principalFromClaims({ sub: 'user-1', client_id: 'agent-1' }, { tenantClaim: 'org_id' }), 'identity', /no "org_id" claim/);
    await fails(() => principalFromClaims(null as never), 'identity', /no token claims/);
  });

  it('refuses a token an application got for itself', async () => {
    await fails(() => principalFromClaims({ sub: 'agent-1', client_id: 'agent-1' }), 'identity', /acting for itself, not for a person/);
  });
});

describe('answering over HTTP', () => {
  it('answers 403 for a refusal', () => {
    assert.deepEqual(
      httpAnswerFor({ status: 'denied', action: 'payments.create', code: 'limit_exceeded', message: 'Limit 1 of the grant is reached.', grantId: 'gr_1', limit: 1 }),
      {
        status: 403,
        headers: { 'content-type': 'application/json' },
        body: { error: 'action_denied', code: 'limit_exceeded', message: 'Limit 1 of the grant is reached.', limit: 1 },
      },
    );
  });

  it('answers 202 for a call that waits for a person', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const decision = (await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 900 } })) as Pending;
    assert.deepEqual(httpAnswerFor(decision, { approvalUrl: (approval) => `https://books.example/approvals/${approval.id}` }), {
      status: 202,
      headers: { 'content-type': 'application/json', 'retry-after': '30' },
      body: {
        status: 'pending_approval',
        approvalId: decision.approval.id,
        expiresAt: '2026-12-12T09:00:00.000Z',
        message: decision.message,
        approvalUrl: `https://books.example/approvals/${decision.approval.id}`,
      },
    });
    assert.ok(!('approvalUrl' in httpAnswerFor(decision).body));
  });
});

describe('the command line', () => {
  const folder = mkdtempSync(join(tmpdir(), 'leash-kit-test-'));
  after(() => rmSync(folder, { recursive: true, force: true }));

  async function run(args: string[], env: Record<string, string> = {}) {
    let out = '';
    let err = '';
    const code = await main(args, { out: (text) => (out += text), err: (text) => (err += text), env });
    return { code, out, err };
  }

  async function exported(options: Parameters<typeof setup>[0] = {}) {
    const { leash } = setup(options);
    const grant = await leash.grants.create(bookkeeper());
    await leash.run({ principal: WHO, action: 'invoices.read', input: { id: 1 } }, () => 'ok');
    await leash.authorize({ principal: WHO, action: 'payroll.run' });
    await leash.grants.revoke(grant.id, { by: 'user-ada' });
    let text = '';
    for await (const line of leash.record.export()) text += line;
    return { text, checkpoint: (await leash.record.checkpoint())! };
  }

  it('says a record is intact, and prints a checkpoint to keep', async () => {
    const { text, checkpoint } = await exported();
    const file = join(folder, 'intact.jsonl');
    writeFileSync(file, text);
    const { code, out, err } = await run(['verify', file]);
    assert.equal(code, 0);
    assert.equal(err, '');
    assert.equal(
      out,
      `${file}: 5 entries (no tenant), positions 1 to 5.\n` +
        'INTACT. Every entry matches its hash and follows the entry before it.\n' +
        `Checkpoint: 5:${checkpoint.hash}\n` +
        'Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to\n' +
        '--expect later proves that nothing up to this point was changed or removed.\n',
    );
    assert.equal((await run(['verify', file, '--expect', `5:${checkpoint.hash}`])).code, 0);
  });

  it('reads a file that came through Windows tools', async () => {
    const { text } = await exported();
    const file = join(folder, 'windows.jsonl');
    writeFileSync(file, '\ufeff' + text.replaceAll('\n', '\r\n') + '\r\n');
    assert.equal((await run(['verify', file])).code, 0);
  });

  it('keeps an entry on one line, whatever characters its text holds', async () => {
    // U+2028, U+2029 and U+0085 are line breaks to many tools. Inside an entry they are ordinary characters.
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    await leash.run({ principal: WHO, action: 'invoices.read', input: { text: 'one\u2028two\u2029three\u0085four\u000bfive\u000csix' } }, () => 'ok');
    let text = '';
    for await (const line of leash.record.export()) text += line;
    assert.equal(text.split('\n').length, 4, 'three entries, three lines');
    const file = join(folder, 'separators.jsonl');
    writeFileSync(file, text);
    const { code, out } = await run(['verify', file]);
    assert.match(out, /3 entries \(no tenant\), positions 1 to 3\.\nINTACT\./);
    assert.equal(code, 0);
    // A file far larger than one read from the disk, so that entries span reads.
    const big = setup();
    await big.leash.grants.create(bookkeeper({ limits: [] }));
    for (let n = 0; n < 40; n++) {
      await big.leash.run({ principal: WHO, action: 'invoices.read', input: { n, text: '\u20ac\u2028\ud83d\ude00'.repeat(1500) } }, () => 'ok');
    }
    let long = '';
    for await (const line of big.leash.record.export()) long += line;
    const bigFile = join(folder, 'big.jsonl');
    writeFileSync(bigFile, long);
    const result = await run(['verify', bigFile]);
    assert.match(result.out, /81 entries \(no tenant\), positions 1 to 81\.\nINTACT\./);
    assert.equal(result.code, 0);
  });

  it('skips empty lines, and nothing else', async () => {
    const { text } = await exported();
    const file = join(folder, 'gaps.jsonl');
    writeFileSync(file, '\n \t\r\n' + text.replaceAll('\n', '\n\n') + '   \n');
    assert.equal((await run(['verify', file])).code, 0);
    writeFileSync(file, text + '\u00a0\n');
    const { code, out } = await run(['verify', file]);
    assert.equal(code, 1);
    assert.match(out, /1 line is not JSON\./);
  });

  it('says where a record was changed', async () => {
    const { text } = await exported();
    const file = join(folder, 'changed.jsonl');
    writeFileSync(file, text.replace('"payroll.run"', '"payroll.view"'));
    const { code, out } = await run(['verify', file]);
    assert.equal(code, 1);
    assert.match(out, /NOT INTACT\.\n {2}entry 4: the hash does not match the content: the entry was changed\n/);
  });

  it('notices entries removed from the end, given a checkpoint', async () => {
    const { text, checkpoint } = await exported();
    const file = join(folder, 'cut.jsonl');
    writeFileSync(file, text.split('\n').slice(0, 3).join('\n') + '\n');
    assert.equal((await run(['verify', file])).code, 0, 'without a checkpoint a shortened record looks whole');
    const { code, out } = await run(['verify', file, '--expect', `5:${checkpoint.hash}`]);
    assert.equal(code, 1);
    assert.match(out, /the record ends at position 3, before the checkpoint at 5: entries were removed from the end/);
  });

  it('notices lines that are not entries', async () => {
    const { text } = await exported();
    const file = join(folder, 'junk.jsonl');
    writeFileSync(file, text + 'not json\n');
    const { code, out } = await run(['verify', file]);
    assert.equal(code, 1);
    assert.match(out, /1 line is not JSON\./);
  });

  it('checks a signed record with its key, and says so when the key is missing or wrong', async () => {
    const { text } = await exported({ recordKey: 'a secret that is long enough' });
    const file = join(folder, 'signed.jsonl');
    writeFileSync(file, text);
    assert.equal((await run(['verify', file, '--key-env', 'RECORD_KEY'], { RECORD_KEY: 'a secret that is long enough' })).code, 0);
    const hex = Buffer.from('a secret that is long enough').toString('hex');
    assert.equal((await run(['verify', file, '--key-hex-env', 'RECORD_KEY_HEX'], { RECORD_KEY_HEX: hex })).code, 0);

    const wrong = await run(['verify', file, '--key-env', 'RECORD_KEY'], { RECORD_KEY: 'another secret, just as long' });
    assert.equal(wrong.code, 1);
    assert.match(wrong.out, /entry 1: the hash does not match the content/);
    const none = await run(['verify', file]);
    assert.equal(none.code, 1);
    assert.match(none.out, /signed with a key, and no key was given to check it with/);
  });

  it('prints the result as JSON when asked', async () => {
    const { text, checkpoint } = await exported();
    const file = join(folder, 'json.jsonl');
    writeFileSync(file, text);
    const { code, out } = await run(['verify', file, '--json']);
    assert.equal(code, 0);
    assert.deepEqual(JSON.parse(out), { ok: true, chain: '', checked: 5, firstSeq: 1, head: checkpoint, problems: [] });
  });

  it('treats an empty file as an empty record', async () => {
    const file = join(folder, 'empty.jsonl');
    writeFileSync(file, '');
    const { code, out } = await run(['verify', file]);
    assert.equal(code, 0);
    assert.match(out, /no entries\./);
  });

  it('answers 2 when it could not run the check', async () => {
    const missing = await run(['verify', join(folder, 'nope.jsonl')]);
    assert.equal(missing.code, 2);
    assert.match(missing.err, /^leash-kit: .*nope\.jsonl/);
    for (const args of [[], ['check', 'x'], ['verify'], ['verify', 'a', 'b'], ['verify', 'a', '--expect'], ['verify', 'a', '--expect', '5:abc'], ['verify', 'a', '--expect', `0:${'0'.repeat(64)}`], ['verify', 'a', '--expect', `9007199254740992:${'0'.repeat(64)}`], ['verify', 'a', '--expect', `${'9'.repeat(40)}:${'0'.repeat(64)}`], ['verify', 'a', '--wat']]) {
      assert.equal((await run(args)).code, 2, args.join(' '));
    }
    assert.match((await run(['verify', 'a', '--key-env', 'NOPE'])).err, /the environment variable NOPE is not set/);
    assert.match((await run(['verify', 'a', '--key-hex-env', 'K'], { K: 'xyz' })).err, /does not hold hex digits/);
    const help = await run(['--help']);
    assert.equal(help.code, 0);
    assert.match(help.out, /^Usage: leash-kit verify <file>/);
  });
});

describe('the package', () => {
  it('exports what the documentation names', () => {
    for (const name of [
      'Leash',
      'LeashError',
      'MemoryStore',
      'GENESIS',
      'Verifier',
      'verifyEntries',
      'principalFromClaims',
      'httpAnswerFor',
      'checkRules',
      'checkLimits',
      'evaluateRules',
      'describeLimit',
      'callDigest',
      'canonicalize',
      'toJson',
    ]) {
      assert.ok(name in api, `${name} is exported`);
    }
  });
});
