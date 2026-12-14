import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { callDigest } from '../src/canonical.js';
import type { Allowed, Decision, Denied } from '../src/types.js';
import { AGENT, FlakyStore, USER, WHO, bookkeeper, fails, setup } from './helpers.js';

function allowed(decision: Decision): Allowed {
  assert.equal(decision.status, 'allowed', decision.status === 'allowed' ? '' : decision.message);
  return decision as Allowed;
}

function denied(decision: Decision): Denied {
  assert.equal(decision.status, 'denied');
  return decision as Denied;
}

describe('authorize', () => {
  it('refuses an agent that has no grant, and writes that down', async () => {
    const { leash, entries } = setup();
    const decision = await leash.authorize({ principal: WHO, action: 'invoices.read', input: { id: 7 } });
    assert.deepEqual(decision, {
      status: 'denied',
      action: 'invoices.read',
      code: 'no_grant',
      message: `Agent "${AGENT}" has no grant to act for user "${USER}".`,
    });
    const [entry] = await entries();
    assert.deepEqual(
      { type: entry?.type, agent: entry?.agent, user: entry?.user, action: entry?.action, input: entry?.input, reason: entry?.reason },
      { type: 'action.denied', agent: AGENT, user: USER, action: 'invoices.read', input: { id: 7 }, reason: { code: 'no_grant', message: decision.status === 'denied' ? decision.message : '' } },
    );
    assert.equal(entry?.inputDigest, callDigest('invoices.read', { id: 7 }, { id: 7 }));
  });

  it('lets through what a rule allows, and records the call before and after', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const decision = allowed(await leash.authorize({ principal: WHO, action: 'invoices.read', input: { id: 7 } }));
    assert.deepEqual(
      { grantId: decision.grantId, rule: decision.rule, action: decision.action, principal: decision.principal, entryId: decision.entryId },
      { grantId: grant.id, rule: 1, action: 'invoices.read', principal: WHO, entryId: 'ev_0003' },
    );
    assert.ok(!('approvalId' in decision));
    let record = await entries();
    assert.equal(record.at(-1)?.type, 'action.allowed', 'the call is on record before it runs');
    assert.deepEqual(
      { grant: record.at(-1)?.grant, rule: record.at(-1)?.rule, input: record.at(-1)?.input, id: record.at(-1)?.id },
      { grant: grant.id, rule: 1, input: { id: 7 }, id: decision.entryId },
    );

    await decision.complete();
    await decision.complete();
    await decision.fail(new Error('too late'));
    record = await entries();
    assert.deepEqual(record.map((entry) => entry.type), ['grant.created', 'action.allowed', 'action.completed']);
    assert.deepEqual(
      { ref: record.at(-1)?.ref, grant: record.at(-1)?.grant, digest: record.at(-1)?.inputDigest, hasInput: 'input' in record.at(-1)! },
      { ref: decision.entryId, grant: grant.id, digest: record[1]?.inputDigest, hasInput: false },
    );
  });

  it('records a failure with its reason', async () => {
    const { leash, entries } = setup();
    await leash.grants.create(bookkeeper());
    const decision = allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
    await decision.fail(new Error('the ledger is locked'));
    await decision.complete();
    const last = (await entries()).at(-1);
    assert.deepEqual({ type: last?.type, error: last?.error, ref: last?.ref }, { type: 'action.failed', error: 'the ledger is locked', ref: decision.entryId });
  });

  it('refuses by rule, by default, and says which', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper());
    assert.deepEqual(await leash.authorize({ principal: WHO, action: 'payroll.run' }), {
      status: 'denied',
      action: 'payroll.run',
      code: 'rule_denied',
      message: 'Rule 5 of the grant refuses "payroll.run". Note on the rule: Payroll is off limits.',
      grantId: grant.id,
      rule: 5,
    });
    assert.deepEqual(await leash.authorize({ principal: WHO, action: 'invoices.delete' }), {
      status: 'denied',
      action: 'invoices.delete',
      code: 'not_allowed',
      message: 'No rule of the grant allows "invoices.delete".',
      grantId: grant.id,
    });
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 10000.01 } })).rule, 4);
    const reasons = (await entries()).filter((entry) => entry.type === 'action.denied').map((entry) => [entry.reason?.code, entry.reason?.rule, entry.grant]);
    assert.deepEqual(reasons, [
      ['rule_denied', 5, grant.id],
      ['not_allowed', undefined, grant.id],
      ['rule_denied', 4, grant.id],
    ]);
  });

  it('applies the grant of the tenant the call is in, and keeps each tenant its own record', async () => {
    const { leash, types } = setup();
    await leash.grants.create(bookkeeper({ tenantId: 'acme' }));
    assert.equal((await leash.authorize({ principal: { ...WHO, tenantId: 'acme' }, action: 'invoices.read' })).status, 'allowed');
    assert.equal(denied(await leash.authorize({ principal: { ...WHO, tenantId: 'globex' }, action: 'invoices.read' })).code, 'no_grant');
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'invoices.read' })).code, 'no_grant');
    assert.deepEqual(await types('acme'), ['grant.created', 'action.allowed']);
    assert.deepEqual(await types('globex'), ['action.denied']);
    assert.deepEqual(await types(), ['action.denied']);
    for (const tenantId of ['acme', 'globex']) assert.ok((await leash.record.verify({ tenantId })).ok);
    assert.ok((await leash.record.verify()).ok);
  });

  it('refuses a call whose arguments it cannot read', async () => {
    const { leash, entries } = setup();
    await leash.grants.create(bookkeeper());
    const loop: Record<string, unknown> = {};
    loop.self = loop;
    const decision = denied(await leash.authorize({ principal: WHO, action: 'invoices.read', input: loop }));
    assert.equal(decision.code, 'invalid_input');
    assert.match(decision.message, /^The arguments of the call could not be read: the value is nested too deeply/);
    const last = (await entries()).at(-1);
    assert.equal(last?.reason?.code, 'invalid_input');
    assert.ok(!('input' in last!));
  });

  it('treats a call without input as a call with no arguments', async () => {
    const { leash, entries } = setup();
    await leash.grants.create(bookkeeper());
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read', input: 'just text' }));
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read', input: null }));
    const record = await entries();
    assert.deepEqual(record[1]?.input, {});
    assert.equal(record[2]?.input, 'just text');
    // Null is how other languages spell "no input". It is the same call, with the same fingerprint.
    assert.deepEqual(record[3]?.input, {});
    assert.equal(record[3]?.inputDigest, record[1]?.inputDigest);
    assert.equal(record[3]?.inputDigest, callDigest('invoices.read', {}, {}));
  });

  it('rejects requests that are malformed, without recording anything', async () => {
    const { leash, types } = setup();
    await fails(leash.authorize({ principal: { agentId: '', userId: USER }, action: 'a' }), 'invalid_request', /agentId/);
    await fails(leash.authorize({ principal: { agentId: AGENT } as never, action: 'a' }), 'invalid_request', /userId/);
    await fails(leash.authorize({ principal: null as never, action: 'a' }), 'invalid_request', /principal/);
    await fails(leash.authorize({ principal: WHO, action: 'not an action' }), 'invalid_request', /action name/);
    await fails(leash.authorize({ principal: WHO, action: 'pay*' }), 'invalid_request');
    await fails(leash.authorize(null as never), 'invalid_request');
    assert.deepEqual(await types(), []);
  });
});

describe('limits', () => {
  it('counts calls and stops at the maximum', async () => {
    const { leash, clock } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 3, per: 'day' }] }));
    for (let n = 0; n < 3; n++) allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
    assert.deepEqual(await leash.authorize({ principal: WHO, action: 'invoices.read' }), {
      status: 'denied',
      action: 'invoices.read',
      code: 'limit_exceeded',
      message: 'Limit 1 of the grant is reached: at most 3 actions per day (UTC). Used so far: 3. This call needs 1.',
      grantId: grant.id,
      limit: 1,
    });
    clock.set('2026-12-11T23:59:59.999Z');
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'invoices.read' })).code, 'limit_exceeded');
    clock.set('2026-12-12T00:00:00.000Z');
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
  });

  it('does not count calls that were refused', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 2, per: 'day' }] }));
    for (let n = 0; n < 5; n++) denied(await leash.authorize({ principal: WHO, action: 'payroll.run' }));
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0);
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
  });

  it('caps a running total, exactly', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(
      bookkeeper({
        rules: [{ action: 'payments.create', effect: 'allow' }],
        limits: [{ action: 'payments.create', max: 0.3, per: 'day', sum: 'amount' }],
      }),
    );
    allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 0.1 } }));
    allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 0.2 } }));
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0.3, '0.1 + 0.2 is exactly 0.3 here');
    const over = denied(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 0.000001 } }));
    assert.equal(over.message, 'Limit 1 of the grant is reached: a total "amount" of at most 0.3 per day (UTC) for actions matching "payments.create". Used so far: 0.3. This call needs 0.000001.');
    allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 0 } }));
  });

  it('refuses a call it cannot measure, including one that tries a negative amount', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(
      bookkeeper({
        rules: [{ action: 'payments.create', effect: 'allow' }],
        limits: [{ action: 'payments.create', max: 100, per: 'day', sum: 'amount' }],
      }),
    );
    for (const input of [{}, { amount: '50' }, { amount: -50 }, { amount: null }]) {
      const decision = denied(await leash.authorize({ principal: WHO, action: 'payments.create', input }));
      assert.equal(decision.code, 'invalid_input');
      assert.equal(decision.limit, 1);
    }
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0, 'a negative amount must not win back room under the cap');
  });

  it('never lets concurrent calls through beyond the maximum', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(
      bookkeeper({
        limits: [
          { max: 10, per: 'day' },
          { action: 'payments.create', max: 55, per: 'day', sum: 'amount' },
        ],
      }),
    );
    const reads = await Promise.all(Array.from({ length: 40 }, () => leash.authorize({ principal: WHO, action: 'invoices.read' })));
    assert.equal(reads.filter((decision) => decision.status === 'allowed').length, 10);
    assert.equal(reads.filter((decision) => decision.status === 'denied' && decision.code === 'limit_exceeded').length, 30);
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 10);

    const other = await leash.grants.create(
      bookkeeper({ userId: 'user-bob', rules: [{ action: 'payments.create', effect: 'allow' }], limits: [{ max: 55, per: 'day', sum: 'amount' }] }),
    );
    const bob = { agentId: AGENT, userId: 'user-bob' };
    const pays = await Promise.all(Array.from({ length: 30 }, () => leash.authorize({ principal: bob, action: 'payments.create', input: { amount: 10 } })));
    assert.equal(pays.filter((decision) => decision.status === 'allowed').length, 5, '5 payments of 10 fit under 55; a sixth does not');
    assert.equal((await leash.grants.usage(other.id))[0]?.used, 50);
    assert.ok((await leash.record.verify()).ok);
  });

  it('counts a call that was let through even if the action then failed', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 2, per: 'day' }] }));
    await allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' })).fail(new Error('broke half way'));
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 1, 'a failed action may have had effects');
  });

  it('gives a share back when the call is released', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(
      bookkeeper({ limits: [{ max: 2, per: 'day' }, { action: 'payments.create', max: 500, per: 'day', sum: 'amount' }] }),
    );
    const decision = allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 400 } }));
    assert.deepEqual((await leash.grants.usage(grant.id)).map((item) => item.used), [1, 400]);
    await decision.release();
    await decision.release();
    await decision.complete();
    assert.deepEqual((await leash.grants.usage(grant.id)).map((item) => item.used), [0, 0]);
    assert.deepEqual((await entries()).map((entry) => entry.type), ['grant.created', 'action.allowed', 'action.released']);
    allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 500 } }));
  });
});

describe('what the rules see', () => {
  it('can be more than the input: facts the product looks up', async () => {
    const { leash, entries } = setup();
    const invoices: Record<string, { total: number; supplier: string }> = { 'inv-1': { total: 120, supplier: 'acme' }, 'inv-2': { total: 20000, supplier: 'acme' } };
    leash.defineAction('invoices.pay', {
      args: (input: { invoiceId: string }, principal) => ({ amount: invoices[input.invoiceId]?.total, supplier: invoices[input.invoiceId]?.supplier, agent: principal.agentId }),
    });
    await leash.grants.create(
      bookkeeper({
        rules: [
          { action: 'invoices.pay', effect: 'allow', when: [{ arg: 'amount', op: 'lte', value: 500 }] },
        ],
        limits: [{ max: 1000, per: 'day', sum: 'amount' }],
      }),
    );
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.pay', input: { invoiceId: 'inv-1' } }));
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'invoices.pay', input: { invoiceId: 'inv-2' } })).code, 'not_allowed');
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'invoices.pay', input: { invoiceId: 'inv-9' } })).code, 'not_allowed', 'an invoice that does not exist has no amount');
    const [, first] = await entries();
    assert.deepEqual(first?.input, { invoiceId: 'inv-1' });
    assert.deepEqual(first?.args, { amount: 120, supplier: 'acme', agent: AGENT });
    assert.equal(first?.inputDigest, callDigest('invoices.pay', { invoiceId: 'inv-1' }, { amount: 120, supplier: 'acme', agent: AGENT }));
  });

  it('refuses the call when the facts cannot be worked out', async () => {
    const { leash, errors, entries } = setup();
    leash.defineAction('a.fails', {
      args: () => {
        throw new Error('the ledger is unreachable');
      },
    });
    leash.defineAction('a.unkept', {
      redact: () => {
        throw new Error('connect ECONNREFUSED db.internal:5432 password=hunter2');
      },
    });
    leash.defineAction('a.text', { args: () => 'not an object' });
    leash.defineAction('a.async', { args: async (input: { n: number }) => ({ n: input.n * 2 }) });
    await leash.grants.create(bookkeeper({ rules: [{ action: 'a.*', effect: 'allow', when: [{ arg: 'n', op: 'exists', value: false }] }, { action: 'a.async', effect: 'allow', when: [{ arg: 'n', op: 'eq', value: 4 }] }] }));
    // What went wrong inside the product's own function is for the product. The agent is told only that it failed.
    const failed = denied(await leash.authorize({ principal: WHO, action: 'a.fails' }));
    assert.deepEqual([failed.code, failed.message], ['invalid_input', 'The arguments of the call could not be read: the action\'s "args" function failed.']);
    const unkept = denied(await leash.authorize({ principal: WHO, action: 'a.unkept' }));
    assert.deepEqual([unkept.code, unkept.message], ['invalid_input', 'The arguments of the call could not be read: the action\'s "redact" function failed.']);
    // The same for an input that cannot be read for a reason of its own.
    const input = { toJSON: () => { throw new Error('secret-host.internal refused the connection'); } };
    const unread = denied(await leash.authorize({ principal: WHO, action: 'a.async', input }));
    assert.deepEqual([unread.code, unread.message], ['invalid_input', 'The arguments of the call could not be read.']);
    assert.deepEqual(
      errors.map((item) => [item.context, (item.error as Error).message]),
      [
        ['args', 'the ledger is unreachable'],
        ['redact', 'connect ECONNREFUSED db.internal:5432 password=hunter2'],
        ['reading the call', 'secret-host.internal refused the connection'],
      ],
    );
    const recorded = JSON.stringify(await entries());
    for (const secret of ['ledger', 'hunter2', 'secret-host']) assert.ok(!recorded.includes(secret), `${secret} is not in the record`);

    // What the kit itself has to say about the arguments is said.
    assert.match(denied(await leash.authorize({ principal: WHO, action: 'a.text' })).message, /"args" function must return a JSON object/);
    assert.equal(
      denied(await leash.authorize({ principal: WHO, action: 'a.async', input: { n: 2n ** 53n + 1n } })).message,
      'The arguments of the call could not be read: a number beyond what a JSON number holds exactly must be given as text.',
    );
    allowed(await leash.authorize({ principal: WHO, action: 'a.async', input: { n: 2 } }));
  });

  it('judges the call as it was sent, whatever the product\'s functions do to what they are handed', async () => {
    const { leash, entries } = setup();
    leash.defineAction('pay', {
      // Written carelessly: both change the object they were given.
      redact: (input) => Object.assign(input as Record<string, unknown>, { iban: '(left out)' }),
      describe: (_input, args) => {
        delete args.amount;
        return 'A payment';
      },
    });
    await leash.grants.create(
      bookkeeper({
        rules: [
          { action: 'pay', effect: 'allow' },
          { action: 'pay', effect: 'deny', when: [{ arg: 'iban', op: 'eq', value: 'BLOCKED' }] },
          { action: 'pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
        ],
        limits: [{ action: 'pay', max: 100, per: 'day', sum: 'amount' }],
      }),
    );
    const blocked = denied(await leash.authorize({ principal: WHO, action: 'pay', input: { iban: 'BLOCKED', amount: 5 } }));
    assert.deepEqual([blocked.code, blocked.rule], ['rule_denied', 2]);
    assert.deepEqual((await entries()).at(-1)?.input, { iban: '(left out)', amount: 5 }, 'what is kept is what redact left');
    const over = denied(await leash.authorize({ principal: WHO, action: 'pay', input: { iban: 'DE02', amount: 400 } }));
    assert.equal(over.code, 'limit_exceeded', 'the amount is still there to be added up');
    const asked = await leash.authorize({ principal: WHO, action: 'pay', input: { iban: 'DE02', amount: 900 } });
    assert.equal(asked.status, 'denied', 'above the limit nobody is asked');
    const fingerprint = (await entries()).at(-1)?.inputDigest;
    assert.equal(fingerprint, callDigest('pay', { iban: 'DE02', amount: 900 }, { iban: 'DE02', amount: 900 }), 'the fingerprint is of the call as it was sent');
  });

  it('keeps out of the record what the product says to leave out, and still fingerprints the real input', async () => {
    const { leash, entries } = setup();
    leash.defineAction('payments.create', { redact: (input) => ({ ...(input as object), iban: '[redacted]' }) });
    await fails(leash.grants.create(bookkeeper()), 'invalid_grant', /"invoices.read" matches none of the actions this product defines/);
    await leash.grants.create(bookkeeper(), { allowUnknownActions: true });
    const input = { amount: 50, iban: 'NL91ABNA0417164300' };
    allowed(await leash.authorize({ principal: WHO, action: 'payments.create', input }));
    const entry = (await entries()).at(-1);
    assert.deepEqual(entry?.input, { amount: 50, iban: '[redacted]' });
    assert.equal(entry?.inputDigest, callDigest('payments.create', input, input));
    assert.ok(!JSON.stringify(await entries()).includes('NL91ABNA0417164300'));
  });

  it('leaves an input that is too large out of the record, and still fingerprints it', async () => {
    const { leash, entries } = setup({ maxStoredInputBytes: 100 });
    await leash.grants.create(bookkeeper());
    const input = { id: 7, attachment: 'x'.repeat(500) };
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read', input }));
    const entry = (await entries()).at(-1);
    assert.deepEqual(entry?.input, { _omitted: 'too large to keep', bytes: 524 });
    assert.equal(entry?.inputDigest, callDigest('invoices.read', input, input));
  });
});

describe('run', () => {
  it('runs the handler only when the call is allowed, and hands back what it returned', async () => {
    const { leash, types } = setup();
    await leash.grants.create(bookkeeper());
    let ran = 0;
    const done = await leash.run({ principal: WHO, action: 'invoices.read', input: { id: 7 } }, (decision) => {
      ran += 1;
      assert.equal(decision.status, 'allowed');
      return { invoice: 7, total: 120 };
    });
    assert.deepEqual(done.status === 'done' && done.value, { invoice: 7, total: 120 });
    assert.equal(done.status === 'done' && done.decision.rule, 1);

    const refused = await leash.run({ principal: WHO, action: 'payroll.run' }, () => {
      ran += 1;
    });
    assert.equal(refused.status, 'denied');
    const waiting = await leash.run({ principal: WHO, action: 'payments.create', input: { amount: 900 } }, () => {
      ran += 1;
    });
    assert.equal(waiting.status, 'pending');
    assert.equal(ran, 1);
    assert.deepEqual(await types(), ['grant.created', 'action.allowed', 'action.completed', 'action.denied', 'approval.requested']);
  });

  it('records a handler that throws, and throws its error on', async () => {
    const { leash, entries } = setup();
    await leash.grants.create(bookkeeper());
    const failure = new RangeError('no such invoice');
    await assert.rejects(
      leash.run({ principal: WHO, action: 'invoices.read' }, async () => {
        throw failure;
      }),
      (error) => error === failure,
    );
    const last = (await entries()).at(-1);
    assert.deepEqual([last?.type, last?.error], ['action.failed', 'no such invoice']);
  });

  it('lets the product say how a returned value should be recorded', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    const outcome = (value: string) => (value === 'later' ? 'incomplete' : value === 'bad' ? { failed: 'the bank said no' } : 'completed');
    for (const value of ['ok', 'bad', 'later']) {
      const result = await leash.run({ principal: WHO, action: 'invoices.read' }, () => value, { outcome });
      assert.equal(result.status === 'done' && result.value, value);
    }
    const record = (await entries()).filter((entry) => entry.type !== 'action.allowed' && entry.type !== 'grant.created');
    assert.deepEqual(record.map((entry) => [entry.type, entry.error]), [
      ['action.completed', undefined],
      ['action.failed', 'the bank said no'],
      ['action.released', undefined],
    ]);
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 2, 'the released call gave its share back');
  });

  it('records a failure without a reason as a failed action, not as a reason that says nothing', async () => {
    const { leash, entries } = setup();
    await leash.grants.create(bookkeeper());
    // What an "outcome" function written without types may hand back.
    const odd = [{}, { failed: undefined }, { failed: null }, { failed: false }, { failed: '' }, { failed: 7 }, 'no such word', 42, null] as unknown[];
    for (const answer of odd) {
      const result = await leash.run({ principal: WHO, action: 'invoices.read' }, () => 'value', { outcome: () => answer as never });
      assert.equal(result.status, 'done');
    }
    const closing = (await entries()).filter((entry) => entry.type !== 'action.allowed' && entry.type !== 'grant.created');
    assert.deepEqual(
      closing.map((entry) => [entry.type, entry.error]),
      odd.map(() => ['action.failed', 'the action failed']),
    );
  });
});

describe('a stored grant that is not what the kit wrote', () => {
  const tamper = async (store: FlakyStore | { get: any; put: any }, change: (grant: any) => void) => {
    const key = `grant//${AGENT}/${USER}`;
    const item = await store.get(key);
    change(item.value);
    assert.equal(await store.put(key, item.value, item.version), true);
  };

  it('is refused, and never half understood', async () => {
    for (const change of [
      (grant: any) => (grant.rules[0].effect = 'permit'),
      (grant: any) => (grant.rules[0].action = [7]),
      (grant: any) => (grant.rules[0].surprise = true),
      (grant: any) => (grant.rules = [{ action: ['*'], effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 'a lot' }] }]),
      (grant: any) => (grant.rules = [{ action: ['*'], effect: 'allow', when: 'always' }]),
      (grant: any) => (grant.limits = [{ action: ['*'], max: 'many', per: 'day' }]),
      (grant: any) => (grant.limits = [{ action: ['*'], max: 5, per: 'fortnight' }]),
    ]) {
      const { leash, store, types } = setup();
      await leash.grants.create(bookkeeper());
      await tamper(store, change);
      await fails(leash.authorize({ principal: WHO, action: 'invoices.read' }), 'store', /a stored grant is not in the expected form/);
      await fails(leash.grants.list(), 'store');
      assert.deepEqual(await types(), ['grant.created'], 'nothing was let through, and nothing was written');
    }
  });

  it('means what the same rule means when a person writes it', async () => {
    const { leash, store } = setup();
    await leash.grants.create(bookkeeper());
    // An action given as text, as people may write it, where the kit stores a list.
    await tamper(store, (grant) => (grant.rules = [{ action: 'invoices.*', effect: 'allow' }]));
    allowed(await leash.authorize({ principal: WHO, action: 'invoices.read' }));
    assert.equal(denied(await leash.authorize({ principal: WHO, action: 'payroll.run' })).code, 'not_allowed');
    assert.deepEqual((await leash.grants.list())[0]?.rules, [{ action: ['invoices.*'], effect: 'allow' }]);
  });
});

describe('when the store fails', () => {
  const down = (store: FlakyStore, when: (operation: string, target: string) => boolean) => {
    store.before = (operation, target) => {
      if (when(operation, target)) throw new Error('the database is down');
    };
  };

  it('does not run the action if the call cannot be put on record', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    down(store, (operation) => operation === 'append');
    let ran = false;
    await assert.rejects(
      leash.run({ principal: WHO, action: 'invoices.read' }, () => {
        ran = true;
      }),
      /the database is down/,
    );
    assert.equal(ran, false, 'no record, no action');
    store.before = () => {};
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0, 'the share of the limit was given back');
  });

  it('does not run the action if the grant cannot be read', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    for (const broken of ['get', 'put']) {
      down(store, (operation) => operation === broken);
      let ran = false;
      await assert.rejects(
        leash.run({ principal: WHO, action: 'invoices.read' }, () => {
          ran = true;
        }),
        /the database is down/,
      );
      assert.equal(ran, false);
      store.before = () => {};
    }
  });

  it('refuses rather than guesses when what the store returns is not what was stored', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    await leash.authorize({ principal: WHO, action: 'invoices.read' });
    const usage = await store.get(`usage/${grant.id}`);
    await store.put(`usage/${grant.id}`, { v: 1, counters: 'garbage' }, usage!.version);
    await fails(leash.authorize({ principal: WHO, action: 'invoices.read' }), 'store', /usage of a grant is not in the expected form/);

    const item = (await store.list('grant/'))[0]!;
    await store.put(item.key, { ...item.value, status: 'whatever' }, item.version);
    await fails(leash.authorize({ principal: WHO, action: 'invoices.read' }), 'store', /stored grant is not in the expected form/);
  });

  it('still returns the result of an action that ran when only the closing entry could not be written', async () => {
    const store = new FlakyStore();
    const { leash, errors, types } = setup({ store });
    await leash.grants.create(bookkeeper());
    const result = await leash.run({ principal: WHO, action: 'invoices.read' }, () => {
      down(store, (operation) => operation === 'append');
      return 'the invoice';
    });
    store.before = () => {};
    assert.equal(result.status === 'done' && result.value, 'the invoice');
    assert.deepEqual(errors.map((item) => item.context), ['recording a completed action']);
    assert.deepEqual(await types(), ['grant.created', 'action.allowed'], 'the record shows a call that was let through and never closed');
  });

  it('does not let a problem in onRecord or notify stop anything', async () => {
    const { leash, errors } = setup({
      onRecord: () => {
        throw new Error('listener broke');
      },
      notify: () => {
        throw new Error('mail server down');
      },
    });
    await leash.grants.create(bookkeeper());
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
    assert.equal((await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 900 } })).status, 'pending');
    assert.ok(errors.some((item) => item.context === 'notify'));
    assert.ok(errors.some((item) => item.context === 'onRecord'));
    assert.ok((await leash.record.verify()).ok);
  });
});

describe('setting up', () => {
  it('needs a store, a sane approval lifetime and a key that is a secret', async () => {
    const { Leash } = await import('../src/leash.js');
    const { MemoryStore } = await import('../src/stores/memory.js');
    await fails(() => new Leash({} as never), 'invalid_request', /needs a store/);
    await fails(() => new Leash({ store: new MemoryStore(), approvalTtlSeconds: 0 }), 'invalid_request', /approvalTtlSeconds/);
    await fails(() => new Leash({ store: new MemoryStore(), recordKey: 'short' }), 'invalid_request', /at least 16 bytes/);
    await fails(() => new Leash({ store: new MemoryStore() }).defineAction('not valid'), 'invalid_request');
  });

  it('signs the record when given a key', async () => {
    const { leash, entries } = setup({ recordKey: 'a secret that is long enough' });
    await leash.grants.create(bookkeeper());
    await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.ok((await entries()).every((entry) => entry.alg === 'hmac-sha256'));
    assert.ok((await leash.record.verify()).ok);
  });
});
