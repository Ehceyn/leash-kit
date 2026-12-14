import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { LeashError } from '../src/errors.js';
import { checkActionName, checkLimits, checkRules, evaluateRules, patternMatches } from '../src/policy.js';
import type { JsonObject, RuleInput } from '../src/types.js';

function decide(rules: RuleInput[], action: string, args: JsonObject = {}) {
  return evaluateRules(checkRules(rules), action, args);
}

function invalid(work: () => unknown, message: RegExp) {
  assert.throws(work, (error: unknown) => {
    assert.ok(error instanceof LeashError, 'a LeashError is expected');
    assert.equal(error.code, 'invalid_grant');
    assert.match(error.message, message);
    return true;
  });
}

describe('action names and patterns', () => {
  it('accepts the names MCP tools and APIs use', () => {
    for (const name of ['pay', 'payments.create', 'pay_supplier', 'invoices:read', 'v1/invoices', 'a-b', '_x', '9lives', 'A'.repeat(128)]) {
      assert.equal(checkActionName(name), name);
    }
  });

  it('refuses names that could be confused with patterns or break keys', () => {
    for (const name of ['', '*', 'pay*', 'pay ment', '.pay', 'pay\n', 'A'.repeat(129), 5, null, undefined, 'p\u00e4y']) {
      assert.throws(() => checkActionName(name), LeashError);
    }
  });

  it('matches exactly, or by what a name starts with', () => {
    assert.ok(patternMatches('payments.create', 'payments.create'));
    assert.ok(!patternMatches('payments.create', 'payments.create2'));
    assert.ok(!patternMatches('payments.create', 'Payments.create'));
    assert.ok(patternMatches('payments.*', 'payments.create'));
    assert.ok(patternMatches('payments.*', 'payments.'));
    assert.ok(!patternMatches('payments.*', 'payments'));
    assert.ok(!patternMatches('payments.*', 'payroll.run'));
    assert.ok(patternMatches('pay*', 'payroll.run'));
    assert.ok(patternMatches('*', 'anything'));
  });
});

describe('checkRules', () => {
  it('stores a rule in one form whatever way it was written', () => {
    assert.deepEqual(checkRules([{ action: 'a', effect: 'allow' }]), [{ action: ['a'], effect: 'allow' }]);
    assert.deepEqual(checkRules([{ action: ['a', 'b.*'], effect: 'deny', when: [], note: 'n' }]), [{ action: ['a', 'b.*'], effect: 'deny', note: 'n' }]);
    assert.deepEqual(checkRules([{ action: '*', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] }]), [
      { action: ['*'], effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    ]);
    assert.deepEqual(checkRules([]), []);
  });

  it('names the faulty field', () => {
    invalid(() => checkRules({}), /^rules: must be a list/);
    invalid(() => checkRules(['x']), /^rules\[0\]: must be an object/);
    invalid(() => checkRules([{ effect: 'allow' }]), /^rules\[0\]\.action: is required/);
    invalid(() => checkRules([{ action: 'a', effect: 'permit' }]), /^rules\[0\]\.effect: must be one of allow, approve, deny/);
    invalid(() => checkRules([{ action: 'a', effect: 'allow', whne: [] }]), /^rules\[0\]: has an unknown field "whne"/);
    invalid(() => checkRules([{ action: 'a b', effect: 'allow' }]), /^rules\[0\]\.action: is not an action name or a pattern/);
    invalid(() => checkRules([{ action: 'a*b', effect: 'allow' }]), /^rules\[0\]\.action: may contain \* only as its last character/);
    invalid(() => checkRules([{ action: '**', effect: 'allow' }]), /only as its last character/);
    invalid(() => checkRules([{ action: [], effect: 'allow' }]), /^rules\[0\]\.action: must name at least one action/);
    invalid(() => checkRules([{ action: ['a', 5], effect: 'allow' }]), /^rules\[0\]\.action\[1\]: must be a string/);
    invalid(() => checkRules([{ action: 'a', effect: 'allow', when: {} }]), /^rules\[0\]\.when: must be a list of conditions/);
    invalid(() => checkRules([{ action: 'a', effect: 'allow', note: 5 }]), /^rules\[0\]\.note: must be a string/);
    invalid(() => checkRules(Array.from({ length: 201 }, () => ({ action: 'a', effect: 'allow' }))), /at most 200 rules/);
  });

  it('checks each condition against what its operator can compare', () => {
    const rule = (condition: unknown) => () => checkRules([{ action: 'a', effect: 'allow', when: [condition] }]);
    invalid(rule({ arg: 'x', op: 'like', value: 1 }), /^rules\[0\]\.when\[0\]\.op: must be one of eq, ne, in, nin, lt, lte, gt, gte, exists/);
    invalid(rule({ arg: '', op: 'eq', value: 1 }), /^rules\[0\]\.when\[0\]\.arg: must name an argument/);
    invalid(rule({ arg: 'a..b', op: 'eq', value: 1 }), /\.arg: must name an argument/);
    invalid(rule({ arg: 'a b', op: 'eq', value: 1 }), /\.arg: must name an argument/);
    invalid(rule({ arg: 'x', op: 'eq', value: null }), /\.value: must be a string, a number or true\/false for "eq"/);
    invalid(rule({ arg: 'x', op: 'ne', value: [1] }), /\.value: must be a string, a number or true\/false for "ne"/);
    invalid(rule({ arg: 'x', op: 'eq', value: Infinity }), /\.value: must be a string, a number or true\/false/);
    invalid(rule({ arg: 'x', op: 'gt', value: '5' }), /\.value: must be a number for "gt"/);
    invalid(rule({ arg: 'x', op: 'lte', value: NaN }), /\.value: must be a number for "lte"/);
    invalid(rule({ arg: 'x', op: 'in', value: [] }), /\.value: must be a list of 1 to 1000 values for "in"/);
    invalid(rule({ arg: 'x', op: 'in', value: 'a' }), /\.value: must be a list of 1 to 1000 values/);
    invalid(rule({ arg: 'x', op: 'nin', value: ['a', 1] }), /\.value: must be a list of strings or a list of numbers for "nin"/);
    invalid(rule({ arg: 'x', op: 'in', value: [true] }), /\.value: must be a list of strings or a list of numbers/);
    invalid(rule({ arg: 'x', op: 'exists', value: 'yes' }), /\.value: must be true or false for "exists"/);
    invalid(rule({ arg: 'x', op: 'eq', value: 1, extra: 1 }), /has an unknown field "extra"/);
    invalid(() => checkRules([{ action: 'a', effect: 'allow', when: Array.from({ length: 21 }, () => ({ arg: 'x', op: 'exists', value: true })) }]), /at most 20 conditions/);
  });

  it('refuses a rule that can match none of the actions the product defines', () => {
    const known = { knownActions: new Set(['payments.create', 'invoices.read']) };
    assert.deepEqual(checkRules([{ action: ['payments.*', 'invoices.read', '*'], effect: 'allow' }], known).length, 1);
    invalid(() => checkRules([{ action: 'paymnts.create', effect: 'deny' }], known), /^rules\[0\]\.action: "paymnts\.create" matches none of the actions this product defines/);
    invalid(() => checkRules([{ action: 'payroll.*', effect: 'deny' }], known), /"payroll\.\*" matches none of the actions/);
    invalid(() => checkLimits([{ action: 'paymnts.create', max: 1, per: 'day' }], known), /^limits\[0\]\.action: "paymnts\.create" matches none/);
  });
});

describe('checkLimits', () => {
  it('stores a limit in one form', () => {
    assert.deepEqual(checkLimits(undefined), []);
    assert.deepEqual(checkLimits([{ max: 100, per: 'day' }]), [{ action: ['*'], max: 100, per: 'day' }]);
    assert.deepEqual(checkLimits([{ action: 'payments.create', max: 2000.5, per: 'month', sum: 'amount', note: 'cap' }]), [
      { action: ['payments.create'], max: 2000.5, per: 'month', sum: 'amount', note: 'cap' },
    ]);
    assert.deepEqual(checkLimits([{ max: 0, per: 'grant' }]), [{ action: ['*'], max: 0, per: 'grant' }]);
  });

  it('names the faulty field', () => {
    invalid(() => checkLimits({}), /^limits: must be a list/);
    invalid(() => checkLimits([{ max: 1, per: 'week' }]), /^limits\[0\]\.per: must be one of minute, hour, day, month, grant/);
    invalid(() => checkLimits([{ max: -1, per: 'day' }]), /^limits\[0\]\.max: must be a number that is zero or more/);
    invalid(() => checkLimits([{ max: '5', per: 'day' }]), /^limits\[0\]\.max: must be a number/);
    invalid(() => checkLimits([{ max: Infinity, per: 'day' }]), /^limits\[0\]\.max: must be a number/);
    invalid(() => checkLimits([{ max: 1.5, per: 'day' }]), /^limits\[0\]\.max: must be a whole number, because this limit counts calls/);
    invalid(() => checkLimits([{ max: 1.0000001, per: 'day', sum: 'amount' }]), /^limits\[0\]\.max: may have at most 6 decimal places/);
    invalid(() => checkLimits([{ max: 1, per: 'day', sum: 'a..b' }]), /^limits\[0\]\.sum: must name an argument/);
    invalid(() => checkLimits([{ max: 1, per: 'day', every: 2 }]), /^limits\[0\]: has an unknown field "every"/);
    invalid(() => checkLimits(Array.from({ length: 51 }, () => ({ max: 1, per: 'day' }))), /at most 50 limits/);
  });
});

describe('evaluateRules', () => {
  it('refuses what no rule allows', () => {
    assert.deepEqual(decide([], 'pay'), { effect: 'deny', message: 'No rule of the grant allows "pay".' });
    assert.deepEqual(decide([{ action: 'read', effect: 'allow' }], 'pay'), { effect: 'deny', message: 'No rule of the grant allows "pay".' });
  });

  it('allows what a rule allows', () => {
    assert.deepEqual(decide([{ action: 'read', effect: 'allow' }], 'read'), { effect: 'allow', rule: 1, message: 'Rule 1 of the grant allows "read".' });
  });

  it('lets a refusal win over approval, and approval over allowing, whatever the order', () => {
    const rules: RuleInput[] = [
      { action: 'pay', effect: 'allow' },
      { action: 'pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }], note: 'Above 500 a person decides.' },
      { action: 'pay', effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 10000 }] },
    ];
    for (const ordered of [rules, [...rules].reverse()]) {
      assert.equal(decide(ordered, 'pay', { amount: 100 }).effect, 'allow');
      assert.equal(decide(ordered, 'pay', { amount: 500 }).effect, 'allow');
      assert.equal(decide(ordered, 'pay', { amount: 500.01 }).effect, 'approve');
      assert.equal(decide(ordered, 'pay', { amount: 10000 }).effect, 'approve');
      assert.equal(decide(ordered, 'pay', { amount: 10000.5 }).effect, 'deny');
    }
    assert.deepEqual(decide(rules, 'pay', { amount: 600 }), {
      effect: 'approve',
      rule: 2,
      message: 'Rule 2 of the grant asks for a person\'s approval of "pay". Note on the rule: Above 500 a person decides.',
    });
    assert.deepEqual(decide(rules, 'pay', { amount: 20000 }), { effect: 'deny', rule: 3, message: 'Rule 3 of the grant refuses "pay".' });
  });

  it('names the first rule of the winning kind', () => {
    const verdict = decide(
      [
        { action: 'x', effect: 'allow' },
        { action: 'pay', effect: 'allow', when: [{ arg: 'amount', op: 'lt', value: 10 }] },
        { action: '*', effect: 'allow' },
        { action: 'pay', effect: 'allow' },
      ],
      'pay',
      { amount: 50 },
    );
    assert.equal(verdict.rule, 3);
  });

  it('applies a rule that refuses or asks, and skips one that allows, when an argument cannot be read', () => {
    const rules: RuleInput[] = [
      { action: 'pay', effect: 'allow' },
      { action: 'pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    ];
    // Leaving the amount out, or sending it as text, must not get around the approval.
    for (const args of [{}, { amount: '9999' }, { amount: null }, { amount: [9999] }, { amount: { value: 9999 } }, { amount: true }] as JsonObject[]) {
      const verdict = decide(rules, 'pay', args);
      assert.equal(verdict.effect, 'approve', JSON.stringify(args));
      assert.equal(verdict.unclear, 'amount');
      assert.match(verdict.message, /could not be checked because "amount" is missing or of the wrong kind, so it was applied/);
    }

    const denyRules: RuleInput[] = [
      { action: 'pay', effect: 'allow' },
      { action: 'pay', effect: 'deny', when: [{ arg: 'supplier', op: 'eq', value: 'blocked' }] },
    ];
    assert.equal(decide(denyRules, 'pay', { supplier: 'acme' }).effect, 'allow');
    assert.equal(decide(denyRules, 'pay', { supplier: 'blocked' }).effect, 'deny');
    assert.equal(decide(denyRules, 'pay', {}).effect, 'deny');
    assert.equal(decide(denyRules, 'pay', { supplier: ['blocked'] }).effect, 'deny');

    const allowOnly: RuleInput[] = [{ action: 'pay', effect: 'allow', when: [{ arg: 'amount', op: 'lte', value: 500 }] }];
    assert.equal(decide(allowOnly, 'pay', { amount: 500 }).effect, 'allow');
    assert.deepEqual(decide(allowOnly, 'pay', {}), {
      effect: 'deny',
      message: 'No rule of the grant allows "pay". A rule that could allow it was not applied because "amount" is missing or of the wrong kind.',
      unclear: 'amount',
    });
    assert.equal(decide(allowOnly, 'pay', { amount: '100' }).effect, 'deny');
  });

  it('settles a rule on the first condition that fails, even when another cannot be read', () => {
    const rules: RuleInput[] = [
      { action: 'pay', effect: 'allow' },
      {
        action: 'pay',
        effect: 'deny',
        when: [
          { arg: 'amount', op: 'gt', value: 10000 },
          { arg: 'currency', op: 'eq', value: 'USD' },
        ],
      },
    ];
    assert.equal(decide(rules, 'pay', { currency: 'EUR' }).effect, 'allow', 'the currency settles it: the rule cannot apply');
    assert.equal(decide(rules, 'pay', { currency: 'USD' }).effect, 'deny', 'the amount is unreadable and nothing rules the rule out');
    assert.equal(decide(rules, 'pay', { amount: 5, currency: 'USD' }).effect, 'allow');
    assert.equal(decide(rules, 'pay', { amount: 20000, currency: 'USD' }).effect, 'deny');
  });

  it('compares like with like only', () => {
    const check = (op: string, value: unknown, arg: unknown) =>
      decide([{ action: 'a', effect: 'allow', when: [{ arg: 'x', op, value } as never] }], 'a', { x: arg } as JsonObject).effect === 'allow';
    assert.ok(check('eq', 5, 5));
    assert.ok(check('eq', 5, 5.0));
    assert.ok(!check('eq', 5, '5'));
    assert.ok(!check('eq', '5', 5));
    assert.ok(!check('eq', true, 1));
    assert.ok(!check('eq', 1, true));
    assert.ok(check('eq', true, true));
    assert.ok(check('eq', 'a', 'a'));
    assert.ok(!check('eq', 'a', 'A'));
    assert.ok(check('ne', 'a', 'b'));
    assert.ok(!check('ne', 'a', 'a'));
    assert.ok(!check('ne', 'a', 5), 'another kind is unknown, not "different"');
    assert.ok(check('in', ['a', 'b'], 'b'));
    assert.ok(!check('in', ['a', 'b'], 'c'));
    assert.ok(!check('in', [1, 2], '1'));
    assert.ok(check('in', [1, 2], 2));
    assert.ok(check('nin', ['a', 'b'], 'c'));
    assert.ok(!check('nin', ['a', 'b'], 'a'));
    assert.ok(!check('nin', ['a', 'b'], 7));
    assert.ok(check('lt', 5, 4.999));
    assert.ok(!check('lt', 5, 5));
    assert.ok(check('lte', 5, 5));
    assert.ok(check('gt', 5, 5.001));
    assert.ok(!check('gt', 5, 5));
    assert.ok(check('gte', 5, 5));
    assert.ok(!check('gte', 5, '6'));
    assert.ok(check('gte', -0, 0));
  });

  it('tests presence with "exists", for any kind of value', () => {
    const rules = (value: boolean): RuleInput[] => [{ action: 'a', effect: 'allow', when: [{ arg: 'memo', op: 'exists', value }] }];
    assert.equal(decide(rules(true), 'a', { memo: 'x' }).effect, 'allow');
    assert.equal(decide(rules(true), 'a', { memo: null }).effect, 'allow');
    assert.equal(decide(rules(true), 'a', {}).effect, 'deny');
    assert.equal(decide(rules(false), 'a', {}).effect, 'allow');
    assert.equal(decide(rules(false), 'a', { memo: [1] }).effect, 'deny');
  });

  it('follows paths into nested arguments, and never into prototypes', () => {
    const rules: RuleInput[] = [{ action: 'a', effect: 'allow', when: [{ arg: 'supplier.country', op: 'eq', value: 'NG' }] }];
    assert.equal(decide(rules, 'a', { supplier: { country: 'NG' } }).effect, 'allow');
    assert.equal(decide(rules, 'a', { supplier: { country: 'GH' } }).effect, 'deny');
    assert.equal(decide(rules, 'a', { supplier: 'NG' }).effect, 'deny');
    assert.equal(decide(rules, 'a', { supplier: [{ country: 'NG' }] }).effect, 'deny');

    for (const arg of ['constructor', 'toString', '__proto__', 'constructor.name', 'hasOwnProperty']) {
      const present: RuleInput[] = [{ action: 'a', effect: 'allow', when: [{ arg, op: 'exists', value: true }] }];
      assert.equal(decide(present, 'a', {}).effect, 'deny', `${arg} is not an argument of an empty call`);
    }
    const own = JSON.parse('{"__proto__":"mine"}') as JsonObject;
    assert.equal(decide([{ action: 'a', effect: 'allow', when: [{ arg: '__proto__', op: 'eq', value: 'mine' }] }], 'a', own).effect, 'allow');
  });

  it('considers only rules whose action matches', () => {
    const rules: RuleInput[] = [
      { action: 'payments.*', effect: 'deny' },
      { action: ['invoices.read', 'invoices.list'], effect: 'allow' },
    ];
    assert.equal(decide(rules, 'invoices.read').effect, 'allow');
    assert.equal(decide(rules, 'invoices.list').effect, 'allow');
    assert.equal(decide(rules, 'invoices.delete').effect, 'deny');
    assert.equal(decide(rules, 'payments.create').rule, 1);
  });
});
