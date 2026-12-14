import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { callDigest } from '../src/canonical.js';
import type { Approval, Decision, Pending } from '../src/types.js';
import { AGENT, FlakyStore, USER, WHO, bookkeeper, fails, setup } from './helpers.js';

const PAY = { principal: WHO, action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' } };
const BOSS = { by: 'user-ada' };

function pending(decision: Decision): Pending {
  assert.equal(decision.status, 'pending', decision.status === 'denied' ? decision.message : '');
  return decision as Pending;
}

describe('asking a person first', () => {
  it('holds the call, tells the product, and says so in the record', async () => {
    const told: Approval[] = [];
    const { leash, entries } = setup({ notify: (approval) => void told.push(approval) });
    const grant = await leash.grants.create(bookkeeper());
    const decision = pending(await leash.authorize(PAY));
    assert.equal(
      decision.message,
      'Rule 3 of the grant asks for a person\'s approval of "payments.create". Note on the rule: Payments above 500 need a person. Request ap_0003 is waiting for a decision until 2026-12-12T09:00:00.000Z.',
    );
    assert.deepEqual(decision.approval, {
      v: 1,
      id: 'ap_0003',
      grantId: grant.id,
      agentId: AGENT,
      userId: USER,
      action: 'payments.create',
      input: { amount: 900, to: 'Acme Ltd' },
      inputDigest: callDigest('payments.create', PAY.input, PAY.input),
      rule: 3,
      reason: 'Rule 3 of the grant asks for a person\'s approval of "payments.create". Note on the rule: Payments above 500 need a person.',
      status: 'pending',
      requestedAt: '2026-12-11T09:00:00.000Z',
      expiresAt: '2026-12-12T09:00:00.000Z',
    });
    assert.deepEqual(told, [decision.approval]);
    assert.deepEqual(await leash.approvals.get('ap_0003'), decision.approval);
    assert.deepEqual(await leash.approvals.list({ status: 'pending' }), [decision.approval]);

    const entry = (await entries()).at(-1);
    assert.deepEqual(
      { type: entry?.type, approval: entry?.approval, grant: entry?.grant, input: entry?.input, reason: entry?.reason, detail: entry?.detail },
      {
        type: 'approval.requested',
        approval: 'ap_0003',
        grant: grant.id,
        input: PAY.input,
        reason: { code: 'approval_required', message: decision.approval.reason, rule: 3 },
        detail: { expiresAt: '2026-12-12T09:00:00.000Z' },
      },
    );
  });

  it('asks once, however often the agent tries again', async () => {
    const told: Approval[] = [];
    const { leash, types } = setup({ notify: (approval) => void told.push(approval) });
    await leash.grants.create(bookkeeper());
    const first = pending(await leash.authorize(PAY));
    for (let n = 0; n < 5; n++) assert.equal(pending(await leash.authorize(PAY)).approval.id, first.approval.id);
    // The same call with its fields in another order is the same call.
    assert.equal(pending(await leash.authorize({ ...PAY, input: { to: 'Acme Ltd', amount: 900 } })).approval.id, first.approval.id);
    assert.equal(told.length, 1);
    assert.deepEqual(await types(), ['grant.created', 'approval.requested']);
  });

  it('asks once when the same call arrives many times at the same moment', async () => {
    const told: Approval[] = [];
    const { leash, types } = setup({ notify: (approval) => void told.push(approval) });
    await leash.grants.create(bookkeeper());
    const decisions = await Promise.all(Array.from({ length: 25 }, () => leash.authorize(PAY)));
    const ids = new Set(decisions.map((decision) => pending(decision).approval.id));
    assert.equal(ids.size, 1);
    assert.equal(told.length, 1);
    assert.deepEqual(await types(), ['grant.created', 'approval.requested']);
    assert.equal((await leash.approvals.list()).length, 1);
  });

  it('lets the approved call through once, and only that call', async () => {
    const { leash, entries, types } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    const approved = await leash.approvals.approve(request.id, { by: 'user-ada', note: 'Checked the invoice.' });
    assert.deepEqual(approved, { ...request, status: 'approved', decidedAt: '2026-12-11T09:00:00.000Z', decidedBy: 'user-ada', note: 'Checked the invoice.' });

    // A different amount, or a different payee, is a different call.
    assert.notEqual(pending(await leash.authorize({ ...PAY, input: { amount: 901, to: 'Acme Ltd' } })).approval.id, request.id);
    assert.notEqual(pending(await leash.authorize({ ...PAY, input: { amount: 900, to: 'Mallory' } })).approval.id, request.id);

    const decision = await leash.authorize(PAY);
    assert.equal(decision.status, 'allowed');
    assert.deepEqual(
      decision.status === 'allowed' && { rule: decision.rule, approvalId: decision.approvalId, grantId: decision.grantId },
      { rule: 3, approvalId: request.id, grantId: grant.id },
    );
    const allowed = (await entries()).at(-1);
    assert.deepEqual(
      { type: allowed?.type, approval: allowed?.approval, approvedBy: allowed?.approvedBy, rule: allowed?.rule },
      { type: 'action.allowed', approval: request.id, approvedBy: 'user-ada', rule: 3 },
    );
    assert.equal((await leash.approvals.get(request.id))?.status, 'used');
    assert.equal((await leash.approvals.get(request.id))?.usedAt, '2026-12-11T09:00:00.000Z');

    // The approval is spent. The same call again needs a new one.
    const again = pending(await leash.authorize(PAY)).approval;
    assert.notEqual(again.id, request.id);
    assert.equal(await leash.approvals.get(request.id), undefined, 'the spent request made way for the new one; the record keeps what happened');
    assert.deepEqual(await types(), [
      'grant.created',
      'approval.requested',
      'approval.approved',
      'approval.requested',
      'approval.requested',
      'action.allowed',
      'approval.requested',
    ]);
    assert.ok((await leash.record.verify()).ok);
  });

  it('carries an approved call out exactly once when it is retried many times at the same moment', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.approvals.approve(request.id, BOSS);
    const decisions = await Promise.all(Array.from({ length: 25 }, () => leash.authorize(PAY)));
    assert.equal(decisions.filter((decision) => decision.status === 'allowed').length, 1);
    const waiting = decisions.filter((decision) => decision.status === 'pending').map((decision) => pending(decision).approval.id);
    assert.equal(waiting.length, 24);
    assert.equal(new Set(waiting).size, 1, 'the others all wait on one new request');
    assert.ok((await leash.record.verify()).ok);
  });

  it('refuses the call when the person says no, and keeps refusing it', async () => {
    const { leash, clock, entries } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    const rejected = await leash.approvals.reject(request.id, { by: 'user-ada', note: 'Wrong supplier.' });
    assert.equal(rejected.status, 'rejected');
    for (let n = 0; n < 2; n++) {
      assert.deepEqual(await leash.authorize(PAY), {
        status: 'denied',
        action: 'payments.create',
        code: 'approval_rejected',
        message: `user-ada rejected this call (request ${request.id}). Note: Wrong supplier.`,
        grantId: grant.id,
        rule: 3,
      });
    }
    assert.equal((await entries()).at(-1)?.reason?.code, 'approval_rejected');
    // After the request's lifetime the agent may ask again.
    clock.forward(86400);
    assert.notEqual(pending(await leash.authorize(PAY)).approval.id, request.id);
  });

  it('does not let anyone decide twice, or decide what is not there', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.approvals.approve(request.id, BOSS);
    await fails(leash.approvals.approve(request.id, BOSS), 'wrong_state', /cannot be decided: it is already approved/);
    await fails(leash.approvals.reject(request.id, BOSS), 'wrong_state', /already approved/);
    await fails(leash.approvals.approve('ap_nope', BOSS), 'not_found', /There is no approval request ap_nope/);
    await fails(leash.approvals.approve(request.id, {} as never), 'invalid_request', /by must be a non-empty string/);
    await fails(leash.approvals.approve(request.id, undefined as never), 'invalid_request');
    await fails(leash.approvals.reject(request.id, { by: 'user-ada', note: 'x'.repeat(501) }), 'invalid_request', /note/);
    assert.equal(await leash.approvals.get('ap_nope'), undefined);
  });

  it('lets one of two people who decide at the same moment win', async () => {
    const { leash, types } = setup();
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    const results = await Promise.allSettled([
      leash.approvals.approve(request.id, { by: 'user-ada' }),
      leash.approvals.reject(request.id, { by: 'user-bob' }),
      leash.approvals.approve(request.id, { by: 'user-cy' }),
    ]);
    assert.equal(results.filter((result) => result.status === 'fulfilled').length, 1);
    assert.equal((await types()).filter((type) => type === 'approval.approved' || type === 'approval.rejected').length, 1);
  });

  it('does not let the agent approve its own request', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    await fails(leash.approvals.approve(request.id, { by: AGENT }), 'invalid_request', /An agent cannot decide its own request/);
    assert.equal((await leash.approvals.get(request.id))?.status, 'pending');
  });

  it('lets a request run out of time, whether or not it was approved', async () => {
    const { leash, clock, types } = setup({ approvalTtlSeconds: 600 });
    await leash.grants.create(bookkeeper());
    const first = pending(await leash.authorize(PAY)).approval;
    assert.equal(first.expiresAt, '2026-12-11T09:10:00.000Z');
    clock.forward(599);
    assert.equal(pending(await leash.authorize(PAY)).approval.id, first.id);
    clock.forward(1);
    await fails(leash.approvals.approve(first.id, BOSS), 'wrong_state', /already expired/);

    const second = pending(await leash.authorize(PAY)).approval;
    assert.notEqual(second.id, first.id);
    await leash.approvals.approve(second.id, BOSS);
    clock.forward(600);
    const third = pending(await leash.authorize(PAY)).approval;
    assert.notEqual(third.id, second.id, 'an approval nobody used in time no longer counts');
    assert.deepEqual(await types(), [
      'grant.created',
      'approval.requested',
      'approval.expired',
      'approval.requested',
      'approval.approved',
      'approval.expired',
      'approval.requested',
    ]);
  });

  it('does not ask a person about a call the limits would stop anyway', async () => {
    const { leash, types } = setup();
    await leash.grants.create(bookkeeper({ limits: [{ action: 'payments.create', max: 1000, per: 'day', sum: 'amount' }] }));
    await leash.authorize({ ...PAY, input: { amount: 400 } });
    const decision = await leash.authorize(PAY);
    assert.equal(decision.status === 'denied' && decision.code, 'limit_exceeded');
    assert.deepEqual(await types(), ['grant.created', 'action.allowed', 'action.denied']);
  });

  it('checks the limits again when the approved call comes back', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ action: 'payments.create', max: 1000, per: 'day', sum: 'amount' }] }));
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.approvals.approve(request.id, BOSS);
    await leash.authorize({ ...PAY, input: { amount: 400 } });
    const decision = await leash.authorize(PAY);
    assert.equal(decision.status === 'denied' && decision.code, 'limit_exceeded');
    assert.equal((await leash.approvals.get(request.id))?.status, 'approved', 'the approval was not spent on a call that was refused');
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 400);
  });

  it('gives the approval back when the call is released', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.approvals.approve(request.id, BOSS);
    const decision = await leash.authorize(PAY);
    assert.equal(decision.status, 'allowed');
    if (decision.status === 'allowed') await decision.release();
    assert.equal((await leash.approvals.get(request.id))?.status, 'approved');
    assert.equal((await leash.authorize(PAY)).status, 'allowed');
    assert.equal((await leash.approvals.get(request.id))?.status, 'used');
  });

  it('binds the approval to the facts the rules saw, not only to the input', async () => {
    const { leash } = setup();
    const invoices: Record<string, number> = { 'inv-1': 900 };
    leash.defineAction('invoices.pay', {
      args: (input: { invoiceId: string }) => ({ amount: invoices[input.invoiceId] }),
      describe: (input: { invoiceId: string }, args) => `Pay invoice ${input.invoiceId}: ${String(args.amount)}`,
    });
    await leash.grants.create(
      bookkeeper({
        rules: [
          { action: 'invoices.pay', effect: 'allow' },
          { action: 'invoices.pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
        ],
      }),
    );
    const call = { principal: WHO, action: 'invoices.pay', input: { invoiceId: 'inv-1' } };
    const request = pending(await leash.authorize(call)).approval;
    assert.equal(request.summary, 'Pay invoice inv-1: 900');
    assert.deepEqual(request.args, { amount: 900 });
    await leash.approvals.approve(request.id, BOSS);
    // The invoice is changed after the person looked at it. Their yes was for 900.
    invoices['inv-1'] = 9000;
    const changed = pending(await leash.authorize(call)).approval;
    assert.notEqual(changed.id, request.id);
    assert.equal(changed.summary, 'Pay invoice inv-1: 9000');
    invoices['inv-1'] = 900;
    assert.equal((await leash.authorize(call)).status, 'allowed');
  });

  it('keeps out of the request what the product says must not be kept', async () => {
    const { leash, errors } = setup();
    leash.defineAction('payments.create', {
      redact: (input) => ({ ...(input as object), card: '[redacted]' }),
      describe: () => {
        throw new Error('template broke');
      },
    });
    await leash.grants.create(bookkeeper(), { allowUnknownActions: true });
    const input = { amount: 900, card: '4111111111111111' };
    const request = pending(await leash.authorize({ principal: WHO, action: 'payments.create', input })).approval;
    assert.deepEqual(request.input, { amount: 900, card: '[redacted]' });
    assert.equal(request.inputDigest, callDigest('payments.create', input, input));
    assert.ok(!('summary' in request), 'a describe function that fails costs the summary, not the call');
    assert.deepEqual(errors.map((item) => item.context), ['describe']);
  });
});

describe('approvals and the off switch', () => {
  it('cancels open requests when the grant is revoked', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const open = pending(await leash.authorize(PAY)).approval;
    const yes = pending(await leash.authorize({ ...PAY, input: { amount: 700 } })).approval;
    await leash.approvals.approve(yes.id, BOSS);
    await leash.grants.revoke(grant.id, { by: 'user-ada', reason: 'Lost trust.' });
    assert.equal((await leash.approvals.get(open.id))?.status, 'cancelled');
    assert.equal((await leash.approvals.get(yes.id))?.status, 'cancelled');
    await fails(leash.approvals.approve(open.id, BOSS), 'wrong_state', /already cancelled/);
    const cancelled = (await entries()).filter((entry) => entry.type === 'approval.cancelled');
    assert.deepEqual(
      cancelled.map((entry) => `${entry.approval} ${entry.by} ${entry.note}`).sort(),
      [`${open.id} user-ada The grant was revoked.`, `${yes.id} user-ada The grant was revoked.`].sort(),
    );
    const decision = await leash.authorize({ ...PAY, input: { amount: 700 } });
    assert.equal(decision.status === 'denied' && decision.code, 'grant_revoked');
  });

  it('does not count a yes given while the grant is paused until it is resumed', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.grants.suspend(grant.id, BOSS);
    await leash.approvals.approve(request.id, BOSS);
    const paused = await leash.authorize(PAY);
    assert.equal(paused.status === 'denied' && paused.code, 'grant_suspended');
    assert.equal((await leash.approvals.get(request.id))?.status, 'approved');
    await leash.grants.resume(grant.id, BOSS);
    assert.equal((await leash.authorize(PAY)).status, 'allowed');
  });

  it('does not open a request for a grant that was revoked a moment ago', async () => {
    // The grant is revoked between the moment the guard read it and the moment the request is stored.
    const store = new FlakyStore();
    const { leash, types } = setup({ store });
    const grant = await leash.grants.create(bookkeeper());
    let revoked: Promise<unknown> | undefined;
    store.before = (operation, target) => {
      if (operation === 'put' && target.startsWith('approval-id/') && revoked === undefined) {
        store.before = () => {};
        revoked = leash.grants.revoke(grant.id, BOSS);
      }
    };
    const decision = await leash.authorize(PAY);
    await revoked;
    assert.equal(decision.status === 'denied' && decision.code, 'grant_revoked');
    assert.deepEqual(await leash.approvals.list({ status: 'pending' }), []);
    assert.ok((await types()).includes('grant.revoked'));
    assert.ok((await leash.record.verify()).ok);
  });
});

describe('waiting for the decision', () => {
  it('answers as soon as the person approves', async () => {
    const { leash } = setup({ notify: (approval) => void setTimeout(() => void leash.approvals.approve(approval.id, BOSS), 20) });
    await leash.grants.create(bookkeeper());
    const started = Date.now();
    const decision = await leash.authorize({ ...PAY, waitForApprovalMs: 5000 });
    assert.equal(decision.status, 'allowed');
    assert.ok(Date.now() - started < 2000, 'the wait ended with the decision, not with the time limit');
  });

  it('answers as soon as the person says no', async () => {
    const { leash } = setup({ notify: (approval) => void setTimeout(() => void leash.approvals.reject(approval.id, BOSS), 20) });
    await leash.grants.create(bookkeeper());
    const decision = await leash.authorize({ ...PAY, waitForApprovalMs: 5000 });
    assert.equal(decision.status === 'denied' && decision.code, 'approval_rejected');
  });

  it('answers pending when nobody decides in time', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const started = Date.now();
    const decision = await leash.authorize({ ...PAY, waitForApprovalMs: 60 });
    assert.equal(decision.status, 'pending');
    const took = Date.now() - started;
    assert.ok(took >= 50 && took < 2000, `waited ${took} ms`);
  });

  it('stops waiting when the caller gives up', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    const controller = new AbortController();
    setTimeout(() => controller.abort(), 30);
    const started = Date.now();
    const decision = await leash.authorize({ ...PAY, waitForApprovalMs: 10000, signal: controller.signal });
    assert.equal(decision.status, 'pending');
    assert.ok(Date.now() - started < 2000);

    const already = new AbortController();
    already.abort();
    assert.equal((await leash.authorize({ ...PAY, waitForApprovalMs: 10000, signal: already.signal })).status, 'pending');
  });

  it('notices a decision made by another process', async () => {
    // Two kits on one store stand for two processes on one database.
    const { leash, store } = setup();
    const other = setup({ store });
    await leash.grants.create(bookkeeper());
    const waiting = leash.authorize({ ...PAY, waitForApprovalMs: 5000 });
    await new Promise((resolve) => setTimeout(resolve, 30));
    const [request] = await other.leash.approvals.list({ status: 'pending' });
    await other.leash.approvals.approve(request!.id, BOSS);
    assert.equal((await waiting).status, 'allowed');
  });

  it('stops the call if the grant is paused or revoked during the wait, even if the person then says yes', async () => {
    for (const stop of ['suspend', 'revoke'] as const) {
      const { leash } = setup({
        notify: (approval) =>
          void setTimeout(async () => {
            const grant = (await leash.grants.list())[0]!;
            if (stop === 'suspend') {
              await leash.grants.suspend(grant.id, BOSS);
              await leash.approvals.approve(approval.id, BOSS);
            } else {
              await leash.grants.revoke(grant.id, BOSS);
            }
          }, 20),
      });
      await leash.grants.create(bookkeeper());
      const decision = await leash.authorize({ ...PAY, waitForApprovalMs: 5000 });
      assert.equal(decision.status === 'denied' && decision.code, stop === 'suspend' ? 'grant_suspended' : 'grant_revoked');
      assert.deepEqual(await leash.approvals.list({ status: 'pending' }), [], 'no request is left open');
    }
  });

  it('refuses a wait that is not a length of time', async () => {
    const { leash } = setup();
    await leash.grants.create(bookkeeper());
    for (const bad of [Number.NaN, -1, Number.POSITIVE_INFINITY, '100' as never]) {
      await fails(leash.authorize({ ...PAY, waitForApprovalMs: bad }), 'invalid_request', /waitForApprovalMs/);
    }
  });
});

describe('keeping the list of requests tidy', () => {
  it('lists by grant, by tenant and by status, oldest first', async () => {
    const { leash, clock } = setup();
    const a = await leash.grants.create(bookkeeper({ tenantId: 'acme' }));
    await leash.grants.create(bookkeeper({ tenantId: 'globex' }));
    const acme = { ...WHO, tenantId: 'acme' };
    const first = pending(await leash.authorize({ ...PAY, principal: acme })).approval;
    clock.forward(1);
    const second = pending(await leash.authorize({ ...PAY, principal: acme, input: { amount: 800 } })).approval;
    clock.forward(1);
    const third = pending(await leash.authorize({ ...PAY, principal: { ...WHO, tenantId: 'globex' } })).approval;
    await leash.approvals.reject(second.id, BOSS);

    assert.deepEqual((await leash.approvals.list()).map((item) => item.id), [first.id, second.id, third.id]);
    assert.deepEqual((await leash.approvals.list({ tenantId: 'acme' })).map((item) => item.id), [first.id, second.id]);
    assert.deepEqual((await leash.approvals.list({ grantId: a.id })).map((item) => item.id), [first.id, second.id]);
    assert.deepEqual((await leash.approvals.list({ grantId: a.id, status: 'pending' })).map((item) => item.id), [first.id]);
    assert.deepEqual((await leash.approvals.list({ status: 'rejected' })).map((item) => item.id), [second.id]);
    assert.deepEqual(await leash.approvals.list({ grantId: 'gr_nope' }), []);
    assert.equal(third.tenantId, 'globex');
  });

  it('marks requests that ran out of time, and later clears them away', async () => {
    const { leash, clock, store, types } = setup({ approvalTtlSeconds: 600 });
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    clock.forward(600);
    assert.deepEqual((await leash.approvals.list()).map((item) => [item.id, item.status]), [[request.id, 'expired']]);
    assert.deepEqual(await leash.approvals.list({ status: 'pending' }), []);
    clock.forward(600);
    assert.equal((await leash.approvals.list()).length, 1, 'kept for one more lifetime');
    clock.forward(1);
    assert.deepEqual(await leash.approvals.list(), []);
    assert.deepEqual(await store.list('approval'), [], 'nothing of the request is left in the store');
    assert.deepEqual(await types(), ['grant.created', 'approval.requested', 'approval.expired'], 'the record still tells what happened');
  });
});

describe('approvals when the store fails', () => {
  const down = (store: FlakyStore, when: (operation: string, target: string) => boolean) => {
    store.before = (operation, target) => {
      if (when(operation, target)) throw new Error('the database is down');
    };
  };

  it('does not count a yes that could not be put on record', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    down(store, (operation, target) => operation === 'append' && target === 'approval.approved');
    await assert.rejects(leash.approvals.approve(request.id, BOSS), /the database is down/);
    store.before = () => {};
    assert.equal((await leash.approvals.get(request.id))?.status, 'pending');
    assert.equal((await leash.authorize(PAY)).status, 'pending');
  });

  it('keeps a no even if it could not be put on record', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    await leash.grants.create(bookkeeper());
    const request = pending(await leash.authorize(PAY)).approval;
    down(store, (operation, target) => operation === 'append' && target === 'approval.rejected');
    await assert.rejects(leash.approvals.reject(request.id, BOSS), /the database is down/);
    store.before = () => {};
    assert.equal((await leash.approvals.get(request.id))?.status, 'rejected');
  });

  it('leaves no request behind that is not on record', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    await leash.grants.create(bookkeeper());
    down(store, (operation, target) => operation === 'append' && target === 'approval.requested');
    await assert.rejects(leash.authorize(PAY), /the database is down/);
    store.before = () => {};
    assert.deepEqual(await store.list('approval'), []);
  });

  it('gives the approval back when the approved call could not be put on record', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    const request = pending(await leash.authorize(PAY)).approval;
    await leash.approvals.approve(request.id, BOSS);
    down(store, (operation, target) => operation === 'append' && target === 'action.allowed');
    await assert.rejects(leash.authorize(PAY), /the database is down/);
    store.before = () => {};
    assert.equal((await leash.approvals.get(request.id))?.status, 'approved', 'the yes is still there to be used');
    assert.equal((await leash.grants.usage(grant.id))[0]?.used, 0);
    assert.equal((await leash.authorize(PAY)).status, 'allowed');
  });
});
