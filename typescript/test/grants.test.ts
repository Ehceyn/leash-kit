import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { AGENT, FlakyStore, USER, WHO, bookkeeper, fails, setup } from './helpers.js';

describe('creating a grant', () => {
  it('stores it, in normal form, and puts it on record', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 100, per: 'day' }], expiresAt: '2027-01-31T00:00:00+01:00' }));
    assert.deepEqual(grant, {
      v: 1,
      id: 'gr_0001',
      agentId: AGENT,
      userId: USER,
      label: 'Bookkeeping assistant',
      rules: [
        { action: ['invoices.read', 'transactions.categorise'], effect: 'allow' },
        { action: ['payments.create'], effect: 'allow' },
        { action: ['payments.create'], effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }], note: 'Payments above 500 need a person.' },
        { action: ['payments.create'], effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 10000 }] },
        { action: ['payroll.*'], effect: 'deny', note: 'Payroll is off limits.' },
      ],
      limits: [{ action: ['*'], max: 100, per: 'day' }],
      status: 'active',
      expiresAt: '2027-01-30T23:00:00.000Z',
      createdAt: '2026-12-11T09:00:00.000Z',
      createdBy: USER,
      updatedAt: '2026-12-11T09:00:00.000Z',
    });
    assert.deepEqual(await leash.grants.get(grant.id), grant);
    assert.deepEqual(await leash.grants.find(WHO), grant);

    const [entry] = await entries();
    assert.equal(entry?.type, 'grant.created');
    assert.deepEqual(
      { agent: entry?.agent, user: entry?.user, grant: entry?.grant, by: entry?.by },
      { agent: AGENT, user: USER, grant: grant.id, by: USER },
    );
    assert.deepEqual(entry?.detail, { label: grant.label, rules: grant.rules, limits: grant.limits, expiresAt: grant.expiresAt });
  });

  it('records who gave it when that is someone else', async () => {
    const { leash, entries } = setup();
    const grant = await leash.grants.create(bookkeeper(), { by: 'admin-grace' });
    assert.equal(grant.createdBy, 'admin-grace');
    assert.equal((await entries())[0]?.by, 'admin-grace');
  });

  it('refuses a second live grant for the same agent and person', async () => {
    const { leash, types } = setup();
    const first = await leash.grants.create(bookkeeper());
    await fails(leash.grants.create(bookkeeper()), 'grant_exists', new RegExp(first.id));
    await leash.grants.suspend(first.id, { by: USER });
    await fails(leash.grants.create(bookkeeper()), 'grant_exists');
    assert.deepEqual(await types(), ['grant.created', 'grant.suspended']);
  });

  it('keeps grants of different agents, people and tenants apart', async () => {
    const { leash } = setup();
    const a = await leash.grants.create(bookkeeper());
    const b = await leash.grants.create(bookkeeper({ agentId: 'agent-other' }));
    const c = await leash.grants.create(bookkeeper({ userId: 'user-bob' }));
    const d = await leash.grants.create(bookkeeper({ tenantId: 'acme' }));
    const e = await leash.grants.create(bookkeeper({ tenantId: 'globex' }));
    assert.equal(new Set([a.id, b.id, c.id, d.id, e.id]).size, 5);
    assert.equal((await leash.grants.find({ ...WHO, tenantId: 'acme' }))?.id, d.id);
    assert.equal((await leash.grants.find(WHO))?.id, a.id);
    assert.equal(await leash.grants.find({ ...WHO, tenantId: 'initech' }), undefined);

    assert.deepEqual((await leash.grants.list()).map((grant) => grant.id), [a.id, b.id, c.id, d.id, e.id]);
    assert.deepEqual((await leash.grants.list({ tenantId: 'acme' })).map((grant) => grant.id), [d.id]);
    assert.deepEqual((await leash.grants.list({ agentId: AGENT })).map((grant) => grant.id), [a.id, c.id, d.id, e.id]);
    assert.deepEqual((await leash.grants.list({ tenantId: 'globex', agentId: AGENT })).map((grant) => grant.id), [e.id]);
    assert.deepEqual((await leash.grants.list({ userId: 'user-bob' })).map((grant) => grant.id), [c.id]);
    assert.deepEqual((await leash.grants.list({ status: 'revoked' })).length, 0);
  });

  it('does not confuse ids that contain the separator used in keys', async () => {
    const { leash } = setup();
    const one = await leash.grants.create(bookkeeper({ agentId: 'a/b', userId: 'c' }));
    const two = await leash.grants.create(bookkeeper({ agentId: 'a', userId: 'b/c' }));
    const three = await leash.grants.create(bookkeeper({ agentId: 'a%2Fb', userId: 'c' }));
    const four = await leash.grants.create(bookkeeper({ tenantId: 'a/b', agentId: 'x', userId: 'y' }));
    assert.equal((await leash.grants.find({ agentId: 'a/b', userId: 'c' }))?.id, one.id);
    assert.equal((await leash.grants.find({ agentId: 'a', userId: 'b/c' }))?.id, two.id);
    assert.equal((await leash.grants.find({ agentId: 'a%2Fb', userId: 'c' }))?.id, three.id);
    assert.equal((await leash.grants.find({ tenantId: 'a/b', agentId: 'x', userId: 'y' }))?.id, four.id);
    assert.deepEqual((await leash.grants.list({ tenantId: 'a' })).length, 0, 'tenant "a" must not see the grants of tenant "a/b"');
    assert.deepEqual((await leash.grants.list({ tenantId: 'a/b' })).map((grant) => grant.id), [four.id]);
  });

  it('refuses what is malformed, and records nothing', async () => {
    const { leash, types } = setup();
    await fails(leash.grants.create({ ...bookkeeper(), agentId: '' }), 'invalid_request', /agentId/);
    await fails(leash.grants.create({ ...bookkeeper(), userId: 'line\nbreak' }), 'invalid_request', /userId/);
    await fails(leash.grants.create({ ...bookkeeper(), tenantId: 'x'.repeat(201) }), 'invalid_request', /tenantId/);
    await fails(leash.grants.create({ ...bookkeeper(), rules: [{ action: 'a', effect: 'maybe' as never }] }), 'invalid_grant', /rules\[0\]\.effect/);
    await fails(leash.grants.create({ ...bookkeeper(), limits: [{ max: -1, per: 'day' }] }), 'invalid_grant', /limits\[0\]\.max/);
    await fails(leash.grants.create({ ...bookkeeper(), expiresAt: '2020-01-01T00:00:00Z' }), 'invalid_grant', /expiresAt: must be in the future/);
    await fails(leash.grants.create({ ...bookkeeper(), expiresAt: '2027-01-01' }), 'invalid_request', /time zone/);
    await fails(leash.grants.create({ ...bookkeeper(), expiresAt: '2027-02-30T00:00:00Z' }), 'invalid_request', /not a valid time/);
    await fails(leash.grants.create({ ...bookkeeper(), label: 5 as never }), 'invalid_request', /label/);
    await fails(leash.grants.create(null as never), 'invalid_request');
    await fails(leash.grants.create(bookkeeper(), { by: '' }), 'invalid_request', /by/);
    assert.deepEqual(await types(), []);
    assert.deepEqual(await leash.grants.list(), []);
  });

  it('catches a misspelt action once the product has defined its actions', async () => {
    const { leash } = setup();
    for (const action of ['invoices.read', 'transactions.categorise', 'payments.create', 'payroll.run']) leash.defineAction(action);
    assert.deepEqual(leash.actions, ['invoices.read', 'transactions.categorise', 'payments.create', 'payroll.run']);
    await leash.grants.create(bookkeeper());
    const typo = bookkeeper({ userId: 'user-bob', rules: [{ action: 'paymnts.create', effect: 'deny' }] });
    await fails(leash.grants.create(typo), 'invalid_grant', /"paymnts\.create" matches none of the actions this product defines/);
    const grant = await leash.grants.create(typo, { allowUnknownActions: true });
    await fails(leash.grants.update(grant.id, { rules: [{ action: 'nope', effect: 'allow' }] }, { by: USER }), 'invalid_grant', /matches none/);
    await leash.grants.update(grant.id, { rules: [{ action: 'nope', effect: 'allow' }] }, { by: USER, allowUnknownActions: true });
  });

  it('is undone when it cannot be recorded', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    store.before = (operation) => {
      if (operation === 'append') throw new Error('the database is down');
    };
    await assert.rejects(leash.grants.create(bookkeeper()), /the database is down/);
    store.before = () => {};
    assert.equal(await leash.grants.find(WHO), undefined, 'a grant that is not on record must not exist');
    assert.deepEqual(await store.list(''), [], 'nothing is left behind');
    await leash.grants.create(bookkeeper());
  });
});

describe('changing a grant', () => {
  it('replaces what is given, keeps the rest, and puts the change on record', async () => {
    const { leash, clock, entries } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 100, per: 'day' }] }));
    clock.forward(60);
    const changed = await leash.grants.update(
      grant.id,
      { rules: [{ action: 'invoices.read', effect: 'allow' }], label: 'Read only', expiresAt: new Date('2027-06-01T00:00:00Z') },
      { by: 'admin-grace' },
    );
    assert.deepEqual(changed, {
      ...grant,
      label: 'Read only',
      rules: [{ action: ['invoices.read'], effect: 'allow' }],
      expiresAt: '2027-06-01T00:00:00.000Z',
      updatedAt: '2026-12-11T09:01:00.000Z',
    });
    assert.deepEqual(await leash.grants.get(grant.id), changed);
    const entry = (await entries()).at(-1);
    assert.equal(entry?.type, 'grant.updated');
    assert.equal(entry?.by, 'admin-grace');
    assert.deepEqual(entry?.detail, { label: 'Read only', rules: changed.rules, limits: changed.limits, expiresAt: changed.expiresAt });

    const cleared = await leash.grants.update(grant.id, { label: null, expiresAt: null, limits: [] }, { by: USER });
    assert.ok(!('label' in cleared) && !('expiresAt' in cleared));
    assert.deepEqual(cleared.limits, []);
    assert.deepEqual(cleared.rules, changed.rules);
  });

  it('takes effect on the very next call', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper());
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
    await leash.grants.update(grant.id, { rules: [] }, { by: USER });
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'denied');
  });

  it('refuses bad changes, unknown grants and revoked grants', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper());
    await fails(leash.grants.update(grant.id, { rules: 'all' as never }, { by: USER }), 'invalid_grant');
    await fails(leash.grants.update(grant.id, { expiresAt: '2020-01-01T00:00:00Z' }, { by: USER }), 'invalid_grant', /in the future/);
    await fails(leash.grants.update(grant.id, {}, {} as never), 'invalid_request', /by/);
    await fails(leash.grants.update('gr_missing', {}, { by: USER }), 'not_found');
    assert.deepEqual(await leash.grants.get(grant.id), grant);
    await leash.grants.revoke(grant.id, { by: USER });
    await fails(leash.grants.update(grant.id, { label: 'x' }, { by: USER }), 'wrong_state', /revoked and cannot be changed/);
  });

  it('is undone when it cannot be recorded', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    const grant = await leash.grants.create(bookkeeper());
    store.before = (operation) => {
      if (operation === 'append') throw new Error('the database is down');
    };
    await assert.rejects(leash.grants.update(grant.id, { rules: [{ action: '*', effect: 'allow' }] }, { by: USER }), /the database is down/);
    store.before = () => {};
    assert.deepEqual(await leash.grants.get(grant.id), grant, 'wider rules that are not on record must not apply');
  });
});

describe('the off switch', () => {
  it('stops the agent at once and leaves a record of who pulled it', async () => {
    const { leash, clock, entries } = setup();
    const grant = await leash.grants.create(bookkeeper());
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
    clock.forward(5);
    const revoked = await leash.grants.revoke(grant.id, { by: 'admin-grace', reason: 'The agent behaved oddly.' });
    assert.deepEqual(
      { status: revoked.status, statusBy: revoked.statusBy, statusAt: revoked.statusAt, statusReason: revoked.statusReason },
      { status: 'revoked', statusBy: 'admin-grace', statusAt: '2026-12-11T09:00:05.000Z', statusReason: 'The agent behaved oddly.' },
    );
    const decision = await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.deepEqual(decision, {
      status: 'denied',
      action: 'invoices.read',
      code: 'grant_revoked',
      message: `The grant of agent "${AGENT}" was revoked.`,
      grantId: grant.id,
    });
    const record = await entries();
    const entry = record.find((item) => item.type === 'grant.revoked');
    assert.deepEqual({ by: entry?.by, note: entry?.note, grant: entry?.grant }, { by: 'admin-grace', note: 'The agent behaved oddly.', grant: grant.id });
    assert.equal(record.at(-1)?.reason?.code, 'grant_revoked');
  });

  it('cannot be undone, and can be pulled twice without harm', async () => {
    const { leash, types } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const revoked = await leash.grants.revoke(grant.id, { by: USER });
    assert.deepEqual(await leash.grants.revoke(grant.id, { by: 'someone-else' }), revoked);
    await fails(leash.grants.resume(grant.id, { by: USER }), 'wrong_state', /cannot be undone/);
    await fails(leash.grants.suspend(grant.id, { by: USER }), 'wrong_state');
    assert.deepEqual(await types(), ['grant.created', 'grant.revoked']);
  });

  it('makes room for a new grant, which starts from nothing', async () => {
    const { leash } = setup();
    const first = await leash.grants.create(bookkeeper({ limits: [{ max: 2, per: 'day' }] }));
    await leash.authorize({ principal: WHO, action: 'invoices.read' });
    await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.equal((await leash.grants.usage(first.id))[0]?.used, 2);
    await leash.grants.revoke(first.id, { by: USER });

    const second = await leash.grants.create(bookkeeper({ limits: [{ max: 2, per: 'day' }] }));
    assert.notEqual(second.id, first.id);
    assert.equal(await leash.grants.get(first.id), undefined, 'the revoked grant is replaced; its history is in the record');
    assert.equal((await leash.grants.usage(second.id))[0]?.used, 0, 'the new grant does not inherit what the old one used');
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
  });

  it('pauses and resumes', async () => {
    const { leash, types } = setup();
    const grant = await leash.grants.create(bookkeeper());
    const suspended = await leash.grants.suspend(grant.id, { by: USER, reason: 'Checking something.' });
    assert.equal(suspended.status, 'suspended');
    assert.deepEqual(await leash.grants.suspend(grant.id, { by: USER }), suspended);
    const denied = await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.equal(denied.status === 'denied' && denied.code, 'grant_suspended');

    const resumed = await leash.grants.resume(grant.id, { by: 'admin-grace' });
    assert.equal(resumed.status, 'active');
    assert.equal(resumed.statusBy, 'admin-grace');
    assert.ok(!('statusReason' in resumed), 'the reason for the pause does not linger');
    assert.deepEqual(await leash.grants.resume(grant.id, { by: USER }), resumed);
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
    assert.deepEqual(await types(), ['grant.created', 'grant.suspended', 'action.denied', 'grant.resumed', 'action.allowed']);
  });

  it('stops one agent everywhere', async () => {
    const { leash } = setup();
    const mine = await leash.grants.create(bookkeeper());
    const acme = await leash.grants.create(bookkeeper({ tenantId: 'acme' }));
    const globex = await leash.grants.create(bookkeeper({ tenantId: 'globex', userId: 'user-bob' }));
    const other = await leash.grants.create(bookkeeper({ agentId: 'agent-other' }));

    const inAcme = await leash.grants.revokeAgent(AGENT, { by: 'security', tenantId: 'acme', reason: 'Incident 42' });
    assert.deepEqual(inAcme.map((grant) => grant.id), [acme.id]);
    const everywhere = await leash.grants.revokeAgent(AGENT, { by: 'security', reason: 'Incident 42' });
    assert.deepEqual(everywhere.map((grant) => grant.id).sort(), [mine.id, globex.id].sort());
    assert.equal((await leash.grants.get(other.id))?.status, 'active', 'other agents are not touched');
    assert.deepEqual(await leash.grants.revokeAgent(AGENT, { by: 'security' }), []);
  });

  it('holds even when the record cannot be written, while resuming does not', async () => {
    const store = new FlakyStore();
    const { leash } = setup({ store });
    const grant = await leash.grants.create(bookkeeper());
    const down = () => {
      store.before = (operation) => {
        if (operation === 'append') throw new Error('the database is down');
      };
    };
    const up = () => {
      store.before = () => {};
    };

    down();
    await assert.rejects(leash.grants.suspend(grant.id, { by: USER }), /the database is down/);
    up();
    assert.equal((await leash.grants.get(grant.id))?.status, 'suspended', 'stopping the agent comes first');

    down();
    await assert.rejects(leash.grants.resume(grant.id, { by: USER }), /the database is down/);
    up();
    assert.equal((await leash.grants.get(grant.id))?.status, 'suspended', 'a resume that is not on record must not count');

    down();
    await assert.rejects(leash.grants.revoke(grant.id, { by: USER }), /the database is down/);
    up();
    assert.equal((await leash.grants.get(grant.id))?.status, 'revoked');
  });

  it('needs to know who', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper());
    await fails(leash.grants.revoke(grant.id, {} as never), 'invalid_request', /by/);
    await fails(leash.grants.revoke(grant.id, undefined as never), 'invalid_request', /by/);
    await fails(leash.grants.revoke('gr_missing', { by: USER }), 'not_found');
    await fails(leash.grants.revoke(grant.id, { by: USER, reason: 'x'.repeat(501) }), 'invalid_request', /reason/);
  });
});

describe('a grant that expires', () => {
  it('stops working at its time, and can then be replaced', async () => {
    const { leash, clock } = setup();
    const grant = await leash.grants.create(bookkeeper({ expiresAt: '2026-12-11T10:00:00Z' }));
    clock.set('2026-12-11T09:59:59.999Z');
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
    clock.set('2026-12-11T10:00:00.000Z');
    const decision = await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.deepEqual(decision, {
      status: 'denied',
      action: 'invoices.read',
      code: 'grant_expired',
      message: `The grant of agent "${AGENT}" expired on 2026-12-11T10:00:00.000Z.`,
      grantId: grant.id,
    });
    const next = await leash.grants.create(bookkeeper());
    assert.notEqual(next.id, grant.id);
    assert.equal((await leash.authorize({ principal: WHO, action: 'invoices.read' })).status, 'allowed');
  });
});

describe('usage', () => {
  it('reports each limit for the current period', async () => {
    const { leash, clock } = setup();
    const grant = await leash.grants.create(
      bookkeeper({
        limits: [
          { max: 100, per: 'day' },
          { action: 'payments.create', max: 1000, per: 'month', sum: 'amount' },
        ],
      }),
    );
    await leash.authorize({ principal: WHO, action: 'invoices.read' });
    await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 199.99 } });
    await leash.authorize({ principal: WHO, action: 'payments.create', input: { amount: 0.01 } });
    assert.deepEqual(await leash.grants.usage(grant.id), [
      { limit: 1, description: 'at most 100 actions per day (UTC)', window: '2026-12-11', used: 3, max: 100, remaining: 97 },
      {
        limit: 2,
        description: 'a total "amount" of at most 1000 per month (UTC) for actions matching "payments.create"',
        window: '2026-12',
        used: 200,
        max: 1000,
        remaining: 800,
      },
    ]);
    clock.set('2026-12-12T00:00:00.000Z');
    const tomorrow = await leash.grants.usage(grant.id);
    assert.deepEqual([tomorrow[0]?.used, tomorrow[0]?.window, tomorrow[1]?.used], [0, '2026-12-12', 200]);
    await fails(leash.grants.usage('gr_missing'), 'not_found');
  });

  it('survives a change of the maximum, and of the other limits', async () => {
    const { leash } = setup();
    const grant = await leash.grants.create(bookkeeper({ limits: [{ max: 5, per: 'day' }] }));
    for (let n = 0; n < 3; n++) await leash.authorize({ principal: WHO, action: 'invoices.read' });
    await leash.grants.update(grant.id, { limits: [{ action: 'payments.create', max: 9, per: 'day' }, { max: 3, per: 'day' }] }, { by: USER });
    const usage = await leash.grants.usage(grant.id);
    assert.deepEqual(usage.map((item) => [item.limit, item.used, item.max, item.remaining]), [
      [1, 0, 9, 9],
      [2, 3, 3, 0],
    ]);
    const denied = await leash.authorize({ principal: WHO, action: 'invoices.read' });
    assert.equal(denied.status === 'denied' && denied.code, 'limit_exceeded');
  });
});
