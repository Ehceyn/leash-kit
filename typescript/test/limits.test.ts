import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { LeashError } from '../src/errors.js';
import { addCharges, describeLimit, firstExceeded, limitId, limitMessage, planCharges, readCounters, subtractCharges, usedIn, type Charge, type Counters } from '../src/limits.js';
import { checkLimits } from '../src/policy.js';
import type { JsonObject, LimitInput } from '../src/types.js';
import { windowKey } from '../src/util.js';

const TIME = '2026-12-11T10:05:30.123Z';

function plan(limits: LimitInput[], action: string, args: JsonObject = {}) {
  return planCharges(checkLimits(limits), action, args, TIME);
}

function charges(limits: LimitInput[], action: string, args: JsonObject = {}): Charge[] {
  const result = plan(limits, action, args);
  assert.ok(result.ok);
  return result.charges;
}

describe('periods', () => {
  it('names the period a moment falls in, by the UTC clock', () => {
    assert.equal(windowKey('minute', TIME), '2026-12-11T10:05');
    assert.equal(windowKey('hour', TIME), '2026-12-11T10');
    assert.equal(windowKey('day', TIME), '2026-12-11');
    assert.equal(windowKey('month', TIME), '2026-12');
    assert.equal(windowKey('grant', TIME), 'all');
  });
});

describe('describeLimit', () => {
  it('puts a limit in words', () => {
    const [a, b, c, d, e] = checkLimits([
      { max: 100, per: 'day' },
      { action: 'payments.create', max: 5, per: 'hour' },
      { action: ['payments.create', 'refunds.*'], max: 2000.5, per: 'month', sum: 'amount' },
      { max: 10000, per: 'grant', sum: 'amount' },
      { max: 3, per: 'minute' },
    ]);
    assert.equal(describeLimit(a!), 'at most 100 actions per day (UTC)');
    assert.equal(describeLimit(b!), 'at most 5 actions matching "payments.create" per hour');
    assert.equal(describeLimit(c!), 'a total "amount" of at most 2000.5 per month (UTC) for actions matching "payments.create", "refunds.*"');
    assert.equal(describeLimit(d!), 'a total "amount" of at most 10000 over the life of the grant');
    assert.equal(describeLimit(e!), 'at most 3 actions per minute');
  });
});

describe('limitId', () => {
  it('depends on what is measured, and not on how much is allowed', () => {
    const [a, b, c, d, e, f] = checkLimits([
      { action: ['x', 'y'], max: 5, per: 'day' },
      { action: ['y', 'x', 'x'], max: 99, per: 'day', note: 'other' },
      { action: ['x', 'y'], max: 5, per: 'hour' },
      { action: ['x', 'y'], max: 5, per: 'day', sum: 'amount' },
      { action: ['x'], max: 5, per: 'day' },
      { max: 5, per: 'day' },
    ]);
    assert.match(limitId(a!), /^[0-9a-f]{16}$/);
    assert.equal(limitId(a!), limitId(b!));
    assert.equal(new Set([a, c, d, e, f].map((limit) => limitId(limit!))).size, 5);
  });
});

describe('planCharges', () => {
  it('charges one call against each limit that covers the action', () => {
    const limits: LimitInput[] = [
      { max: 100, per: 'day' },
      { action: 'payments.*', max: 5, per: 'hour' },
      { action: 'payroll.run', max: 1, per: 'month' },
    ];
    const result = charges(limits, 'payments.create');
    assert.deepEqual(
      result.map((charge) => [charge.limit, charge.window, charge.add, charge.max]),
      [
        [1, '2026-12-11', 1_000_000n, 100_000_000n],
        [2, '2026-12-11T10', 1_000_000n, 5_000_000n],
      ],
    );
    assert.deepEqual(charges(limits, 'invoices.read').map((charge) => charge.limit), [1]);
    assert.deepEqual(charges([], 'anything'), []);
  });

  it('adds up an argument when the limit names one', () => {
    const limits: LimitInput[] = [{ action: 'payments.create', max: 2000, per: 'day', sum: 'amount' }];
    const [charge] = charges(limits, 'payments.create', { amount: 199.99 });
    assert.equal(charge?.add, 199_990_000n);
    assert.equal(charge?.max, 2_000_000_000n);
    assert.equal(charges(limits, 'payments.create', { amount: 0 })[0]?.add, 0n);
    assert.equal(charges([{ max: 5, per: 'day', sum: 'order.total' }], 'buy', { order: { total: 2.5 } })[0]?.add, 2_500_000n);
  });

  it('refuses a call it cannot measure', () => {
    const limits: LimitInput[] = [
      { max: 100, per: 'day' },
      { action: 'payments.create', max: 2000, per: 'day', sum: 'amount' },
    ];
    for (const args of [{}, { amount: '50' }, { amount: -1 }, { amount: null }, { amount: [1] }, { amount: true }] as JsonObject[]) {
      const result = plan(limits, 'payments.create', args);
      assert.deepEqual(result, {
        ok: false,
        limit: 2,
        message:
          'Limit 2 of the grant adds up "amount", which must be a number that is zero or more. It is missing or not such a number, so the call was refused.',
      });
    }
    // A limit that does not cover the action asks nothing of its arguments.
    assert.ok(plan(limits, 'invoices.read', {}).ok);
  });

  it('keeps one total for limits that measure the same thing, under the stricter maximum', () => {
    const result = charges(
      [
        { action: ['a', 'b'], max: 10, per: 'day' },
        { action: ['b', 'a'], max: 3, per: 'day' },
        { action: ['a', 'b'], max: 7, per: 'day' },
      ],
      'a',
    );
    assert.equal(result.length, 1);
    assert.equal(result[0]?.max, 3_000_000n);
    assert.equal(result[0]?.limit, 2);
  });
});

describe('running totals', () => {
  const limits = checkLimits([
    { max: 3, per: 'day' },
    { action: 'pay', max: 100, per: 'day', sum: 'amount' },
  ]);
  const live = new Set(limits.map(limitId));
  const chargesFor = (amount: number, time = TIME) => {
    const result = planCharges(limits, 'pay', { amount }, time);
    assert.ok(result.ok);
    return result.charges;
  };

  it('adds charges up to the maximum and not beyond', () => {
    let counters: Counters = {};
    for (const amount of [40, 40]) {
      assert.equal(firstExceeded(counters, chargesFor(amount)), undefined);
      counters = addCharges(counters, chargesFor(amount), live);
    }
    const over = firstExceeded(counters, chargesFor(20.01));
    assert.equal(over?.charge.limit, 2);
    assert.equal(over?.used, 80_000_000n);
    assert.equal(
      limitMessage(limits[1]!, over!.charge, over!.used),
      'Limit 2 of the grant is reached: a total "amount" of at most 100 per day (UTC) for actions matching "pay". Used so far: 80. This call needs 20.01.',
    );
    assert.equal(firstExceeded(counters, chargesFor(20)), undefined, 'exactly the maximum is allowed');
    counters = addCharges(counters, chargesFor(20), live);
    const full = firstExceeded(counters, chargesFor(0));
    assert.equal(full?.charge.limit, 1, 'the count is now full, even for a call that adds no value');
    assert.equal(limitMessage(limits[0]!, full!.charge, full!.used), 'Limit 1 of the grant is reached: at most 3 actions per day (UTC). Used so far: 3. This call needs 1.');
  });

  it('starts again in a new period', () => {
    let counters = addCharges({}, chargesFor(100), live);
    assert.ok(firstExceeded(counters, chargesFor(1)) !== undefined);
    const tomorrow = '2026-12-12T00:00:00.000Z';
    assert.equal(firstExceeded(counters, chargesFor(100, tomorrow)), undefined);
    counters = addCharges(counters, chargesFor(100, tomorrow), live);
    assert.equal(usedIn(counters, chargesFor(0, tomorrow)[1]!), 100_000_000n);
    assert.equal(usedIn(counters, chargesFor(0)[1]!), 0n, 'the old period is no longer kept');
  });

  it('takes charges back, never below zero, and only in the same period', () => {
    let counters = addCharges({}, chargesFor(30), live);
    counters = subtractCharges(counters, chargesFor(30));
    assert.equal(usedIn(counters, chargesFor(0)[0]!), 0n);
    assert.equal(usedIn(counters, chargesFor(0)[1]!), 0n);
    counters = subtractCharges(counters, chargesFor(30));
    assert.equal(usedIn(counters, chargesFor(0)[1]!), 0n);

    counters = addCharges({}, chargesFor(30), live);
    counters = subtractCharges(counters, chargesFor(30, '2026-12-12T00:00:00.000Z'));
    assert.equal(usedIn(counters, chargesFor(0)[1]!), 30_000_000n);
  });

  it('drops the totals of limits the grant no longer has', () => {
    const counters = addCharges({}, chargesFor(30), live);
    const onlyCount = new Set([limitId(limits[0]!)]);
    const next = addCharges(counters, [], onlyCount);
    assert.deepEqual(Object.keys(next), [limitId(limits[0]!)]);
  });

  it('reads stored totals strictly', () => {
    assert.deepEqual(readCounters(undefined), {});
    assert.deepEqual(readCounters({ v: 1, counters: { '0123456789abcdef': { window: 'all', used: '5' } } }), { '0123456789abcdef': { window: 'all', used: '5' } });
    for (const bad of [
      {},
      { counters: [] },
      { counters: { short: { window: 'all', used: '5' } } },
      { counters: { '0123456789abcdef': { window: 'all', used: 5 } } },
      { counters: { '0123456789abcdef': { window: 'all', used: '-5' } } },
      { counters: { '0123456789abcdef': { window: 'all', used: '1e3' } } },
      { counters: { '0123456789abcdef': 'x' } },
      JSON.parse('{"counters":{"__proto__":{"window":"all","used":"5"}}}'),
    ]) {
      assert.throws(() => readCounters(bad), (error: unknown) => error instanceof LeashError && error.code === 'store', JSON.stringify(bad));
    }
  });
});
