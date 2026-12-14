/**
 * Builds the test vectors in spec/vectors: cases with their expected answers,
 * which every implementation of the format must reproduce.
 *
 *   npm run vectors          writes the files
 *   npm test                 fails if the files differ from what this builds
 *
 * The expected answers come from this library. Its own tests check it against
 * outside sources (RFC 8785, known SHA-256 values) and against behaviour
 * spelled out case by case; the vectors then carry that behaviour to the
 * Python library.
 */
import { mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { callDigest, canonicalize, formatMicros, hmacSha256, sha256, toJson, toMicros } from '../src/canonical.js';
import { LeashError } from '../src/errors.js';
import { addCharges, describeLimit, firstExceeded, limitId, limitMessage, planCharges, subtractCharges, type Counters } from '../src/limits.js';
import { checkActionName, checkLimits, checkRules, evaluateRules, patternMatches } from '../src/policy.js';
import { RecordLog, verifyEntries, type VerifyOptions } from '../src/record.js';
import { MemoryStore } from '../src/stores/memory.js';
import type { Json, JsonObject, Limit, Principal, Rule } from '../src/types.js';
import { addSeconds, checkId, keys, readTime, windowKey } from '../src/util.js';
import { runScenario, type Scenario } from './scenario.js';

/** spec/vectors, seen from the compiled file in typescript/build/test. */
export const VECTORS_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'spec', 'vectors');

function outcome<T>(work: () => T): { ok: T } | { error: { code: string; message: string } } {
  try {
    return { ok: work() };
  } catch (error) {
    if (error instanceof LeashError) return { error: { code: error.code, message: error.message } };
    throw error;
  }
}

// ------------------------------------------------------------- numbers

/** Samples from RFC 8785, appendix B: IEEE 754 bits and the text they must be written as. */
export const RFC8785_NUMBERS: Array<[string, string]> = [
  ['0000000000000000', '0'],
  ['8000000000000000', '0'],
  ['0000000000000001', '5e-324'],
  ['8000000000000001', '-5e-324'],
  ['7fefffffffffffff', '1.7976931348623157e+308'],
  ['ffefffffffffffff', '-1.7976931348623157e+308'],
  ['4340000000000000', '9007199254740992'],
  ['c340000000000000', '-9007199254740992'],
  ['4430000000000000', '295147905179352830000'],
  ['44b52d02c7e14af5', '9.999999999999997e+22'],
  ['44b52d02c7e14af6', '1e+23'],
  ['44b52d02c7e14af7', '1.0000000000000001e+23'],
  ['444b1ae4d6e2ef4e', '999999999999999700000'],
  ['444b1ae4d6e2ef4f', '999999999999999900000'],
  ['444b1ae4d6e2ef50', '1e+21'],
  ['3eb0c6f7a0b5ed8c', '9.999999999999997e-7'],
  ['3eb0c6f7a0b5ed8d', '0.000001'],
  ['41b3de4355555553', '333333333.3333332'],
  ['41b3de4355555554', '333333333.33333325'],
  ['41b3de4355555555', '333333333.3333333'],
  ['41b3de4355555556', '333333333.3333334'],
  ['41b3de4355555557', '333333333.33333343'],
  ['becbf647612f3696', '-0.0000033333333333333333'],
  ['43143ff3c1cb0959', '1424953923781206.2'],
];

export function fromBits(bits: string): number {
  return Buffer.from(bits, 'hex').readDoubleBE(0);
}

function toBits(value: number): string {
  const buffer = Buffer.alloc(8);
  buffer.writeDoubleBE(value, 0);
  return buffer.toString('hex');
}

function numbers(): any {
  const values: number[] = RFC8785_NUMBERS.map(([bits]) => fromBits(bits));
  // Amounts as people write them, powers of ten, and values around the places where the way of writing changes.
  for (let cents = 0; cents <= 300; cents += 7) values.push(cents / 100);
  // Read from decimal text, not computed: what `10 ** -5` gives differs between versions of
  // one JavaScript engine, and this file must come out the same wherever it is built.
  for (let exponent = -12; exponent <= 25; exponent++) {
    values.push(Number(`1e${exponent}`), Number(`1.5e${exponent}`), Number(`-1e${exponent}`));
  }
  // Their neighbours one step away, which is what arithmetic that is not exact hands a program.
  values.push(1.5000000000000002e-9, 1.5000000000000002e-8, 0.000009999999999999999, 0.000014999999999999999, 0.000015000000000000002);
  values.push(0.00009999999999999999, 0.00015000000000000001, 0.15000000000000002, 1.0000000000000001e23, 1.4999999999999999e23, 1.5000000000000002e25);
  values.push(0.1 + 0.2, 199.99, 0.1, 0.2, 0.3, 1 / 3, 2 / 3, 100, 1e21, 1e-7, 123456789012345680000, 0.000001, 0.0000001, 0.1234567, 0.0000005);
  values.push(Number.MAX_SAFE_INTEGER, Number.MAX_SAFE_INTEGER + 2, Number.MIN_VALUE, Number.MAX_VALUE, Number.EPSILON, 4.35, 2.675, 1.005, 5e-7, 999999.9999995);
  // Bit patterns from a fixed pseudo-random sequence (xorshift64), so every run builds the same file.
  let state = 0x9e3779b97f4a7c15n;
  while (values.length < 1411) {
    state ^= (state << 13n) & 0xffffffffffffffffn;
    state ^= state >> 7n;
    state ^= (state << 17n) & 0xffffffffffffffffn;
    const value = fromBits(state.toString(16).padStart(16, '0'));
    if (Number.isFinite(value)) values.push(value);
  }
  return {
    about:
      'Numbers as IEEE 754 double bits (hex, big-endian), the text RFC 8785 writes them as, and their value in millionths ' +
      '(rounded up beyond six decimals; null when the number is negative).',
    cases: values.map((value) => {
      const micros = toMicros(value);
      return { bits: toBits(value), text: canonicalize(value), micros: micros === undefined ? null : micros.toString() };
    }),
    micros: [0n, 1n, 999999n, 1000000n, 199990000n, 1500000n, 123456789012345678901234567890n, 300000n, 10n ** 27n].map((micros) => ({
      micros: micros.toString(),
      text: formatMicros(micros),
    })),
  };
}

// ----------------------------------------------------------- canonical

function canonical(): any {
  const values: Array<[string, Json]> = [
    ['the example of RFC 8785, section 3.2.2', { numbers: [333333333.3333333, 1e30, 4.5, 0.002, 1e-27], string: '\u20ac$\u000f\nA\'B"\\\\"/', literals: [null, true, false] }],
    [
      'keys sort by UTF-16 code units (RFC 8785, section 3.2.3)',
      { '\u20ac': 'Euro Sign', '\r': 'Carriage Return', '\ufb33': 'Hebrew Letter Dalet With Dagesh', '1': 'One', '\ud83d\ude00': 'Emoji: Grinning Face', '\u0080': 'Control', '\u00f6': 'Latin Small Letter O With Diaeresis' },
    ],
    ['empty object', {}],
    ['empty list', []],
    ['empty text', ''],
    ['null', null],
    ['true', true],
    ['a number alone', -12.5],
    ['nested', { b: [{ z: 1, a: [] }, [[]], {}], a: { c: null, b: false, a: 'x' } }],
    ['keys that look like numbers stay text and sort as text', { '10': 1, '9': 2, '1': 3, '01': 4, '-1': 5, '': 6 }],
    ['text that needs escaping', 'quote " backslash \\ slash / tab \t newline \n return \r backspace \b formfeed \f null \u0000 unit \u001f del \u007f'],
    ['text that is written as it is', 'line separator \u2028 paragraph separator \u2029 nbsp \u00a0 bom \ufeff astral \ud83d\ude00 \u{10ffff} accents \u00e9 e\u0301'],
    ['keys with awkward names', { __proto__: 1, constructor: 2, toString: 3, 'a.b': 4, 'a b': 5, 'A': 6, 'a': 7 } as unknown as Json],
    ['a call', { action: 'payments.create', args: { amount: 900, to: 'Acme Ltd' }, input: { to: 'Acme Ltd', amount: 900 } }],
    ['whole numbers written with a fraction of zero', [1.0, 100.0, -0, 1e2, 2.5e3]],
  ];
  // JSON.parse sets a key named __proto__ as an ordinary key, which a literal would not.
  values[12] = ['keys with awkward names', JSON.parse('{"__proto__":1,"constructor":2,"toString":3,"a.b":4,"a b":5,"A":6,"a":7}') as Json];
  const key = 'a secret that is long enough';
  return {
    about: 'JSON values, their canonical text (RFC 8785) and the SHA-256 of that text in UTF-8.',
    cases: values.map(([name, value]) => {
      const text = canonicalize(value);
      return { name, value, text, sha256: sha256(text) };
    }),
    hmac: ['', 'abc', canonicalize({ a: 1 })].map((text) => ({ key, text, hmac: hmacSha256(new TextEncoder().encode(key), text) })),
    repair: [
      'plain',
      'half a pair at the end \ud83d',
      '\ude00 half a pair at the start',
      'two halves the wrong way round \ude00\ud83d',
      'a whole pair \ud83d\ude00 stays',
    ].map((input) => ({ input, output: toJson(input) })),
    digests: [
      { action: 'invoices.read', input: {}, args: {} },
      { action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' }, args: { amount: 900, to: 'Acme Ltd' } },
      { action: 'payments.create', input: { to: 'Acme Ltd', amount: 900.0 }, args: { to: 'Acme Ltd', amount: 900 } },
      { action: 'invoices.pay', input: { invoiceId: 'inv-1' }, args: { amount: 300, supplier: 'acme' } },
      { action: 'invoices.read', input: 'just text', args: {} },
      { action: 'a', input: [1, [2, { b: null }]], args: { n: 0.1 } },
    ].map((call) => ({ ...call, digest: callDigest(call.action, call.input as Json, call.args as JsonObject) })),
  };
}

// --------------------------------------------------------- time and keys

function times(): any {
  const inputs = [
    '2027-01-31T00:00:00Z',
    '2027-01-31T00:00:00.000Z',
    '2027-01-31T09:30:00.5+01:00',
    '2027-01-31T09:30+01:00',
    '2027-01-31T09:30:00.123456789Z',
    '2027-01-31T09:30:00.9999Z',
    '2027-01-31T23:59:59-11:30',
    '2028-02-29T12:00:00Z',
    '2027-02-29T12:00:00Z',
    '2027-13-01T00:00:00Z',
    '2027-00-10T00:00:00Z',
    '2027-04-31T00:00:00Z',
    '2027-01-31T24:00:00Z',
    '2027-01-31T23:60:00Z',
    '2027-01-31T23:59:60Z',
    '2027-01-31T00:00:00',
    '2027-01-31',
    '2027-01-31 00:00:00Z',
    '2027-01-31t00:00:00z',
    '2027-01-31T00:00:00+24:00',
    '2027-01-31T00:00:00+01:60',
    '2027-01-31T00:00:00+0100',
    '0001-01-01T00:00:00Z',
    '0001-01-01T00:00:00+00:01',
    '0000-06-01T00:00:00Z',
    '9999-12-31T23:59:59.999Z',
    '9999-12-31T23:59:59-00:01',
    '0099-03-01T00:00:00Z',
    '2027-01-31T00:00:00Z\n',
    ' 2027-01-31T00:00:00Z',
    '\u0662\u0660\u0662\u0667-01-31T00:00:00Z',
    '',
  ];
  const moments = ['2026-12-11T09:05:59.999Z', '2026-12-31T23:59:59.999Z', '2027-01-01T00:00:00.000Z', '0001-01-01T00:00:00.000Z'];
  return {
    about: 'Reading times that people pass in, naming the period a moment falls in, and adding seconds.',
    read: inputs.map((input) => ({ input, ...outcome(() => readTime(input, 'expiresAt')) })),
    windows: moments.flatMap((time) => (['minute', 'hour', 'day', 'month', 'grant'] as const).map((per) => ({ per, time, key: windowKey(per, time) }))),
    add: [
      ['2026-12-11T09:00:00.000Z', 86400],
      ['2026-12-31T23:59:59.999Z', 0.001],
      ['2026-12-11T09:00:00.000Z', -600],
      ['2026-12-11T09:00:00.000Z', 0.0005],
      ['2026-12-11T09:00:00.000Z', 1.9999],
      ['2028-02-28T23:59:59.000Z', 1],
    ].map(([time, seconds]) => ({ time, seconds, output: addSeconds(time as string, seconds as number) })),
  };
}

function names(): any {
  const principals: Principal[] = [
    { agentId: 'agent-books', userId: 'user-ada' },
    { agentId: 'agent-books', userId: 'user-ada', tenantId: 'acme' },
    { agentId: 'https://agents.example/books', userId: 'auth0|6501', tenantId: 'a/b%c' },
    { agentId: '100%', userId: '%2F', tenantId: '%' },
    { agentId: 'agent \u00e9\ud83d\ude00', userId: 'user with spaces', tenantId: 'T' },
  ];
  const ids = ['gr_0001', 'a', 'x'.repeat(200), 'x'.repeat(201), '\ud83d\ude00'.repeat(200), '\ud83d\ude00'.repeat(201), '', 'tab\there', 'line\nbreak', 'del\u007f', 'nul\u0000', 'ok \u00a0\u2028', 'half \ud83d'];
  const actions = ['payments.create', 'a', '_x', '9lives', 'a/b:c-d.e_f', 'A'.repeat(128), 'A'.repeat(129), '', '.a', '-a', 'pay*', 'a b', 'a\n', 'caf\u00e9', '*'];
  return {
    about: 'Where things are kept in the store, and which ids and action names are accepted.',
    keys: principals.map((principal) => ({
      principal,
      grant: keys.grant(principal),
      grantsOfTenant: keys.grantsOfTenant(principal.tenantId ?? ''),
      grantsOfAgent: keys.grantsOfAgent(principal.tenantId ?? '', principal.agentId),
      grantId: keys.grantId('gr_0001'),
      usage: keys.usage('gr_0001'),
      approval: keys.approval(principal.tenantId, 'gr_0001', 'f'.repeat(64)),
      approvalsOfGrant: keys.approvalsOfGrant(principal.tenantId, 'gr_0001'),
      approvalsOfTenant: keys.approvalsOfTenant(principal.tenantId ?? ''),
      approvalId: keys.approvalId('ap_0002'),
    })),
    ids: ids.map((value) => ({ value, ...outcome(() => checkId(value, 'id')) })),
    actions: actions.map((value) => ({ value, ...outcome(() => checkActionName(value)) })),
    patterns: [
      ['*', 'anything.at.all', true],
      ['payments.*', 'payments.create', true],
      ['payments.*', 'payments.', true],
      ['payments.*', 'payments', false],
      ['payments.*', 'payment.create', false],
      ['pay*', 'payroll.run', true],
      ['payments.create', 'payments.create', true],
      ['payments.create', 'payments.create.now', false],
      ['payments.create', 'Payments.create', false],
    ].map(([pattern, action, matches]) => {
      if (patternMatches(pattern as string, action as string) !== matches) throw new Error(`pattern case is wrong: ${String(pattern)}`);
      return { pattern, action, matches };
    }),
  };
}

// --------------------------------------------------------------- policy

function policy(): JsonObject {
  const known = ['invoices.read', 'payments.create', 'payments.refund', 'payroll.run'];
  const when = (condition: unknown) => [{ action: 'a', effect: 'allow', when: [condition] }];
  const ruleInputs: Array<{ input: unknown; known?: string[] }> = [
    { input: [] },
    { input: [{ action: 'invoices.read', effect: 'allow' }] },
    { input: [{ action: ['invoices.read', 'payments.*'], effect: 'approve', when: [], note: 'Ask first.' }] },
    { input: [{ action: '*', effect: 'deny', when: null, note: null }] },
    { input: [{ note: 'n', when: [{ value: 500, op: 'gt', arg: 'amount' }], effect: 'allow', action: 'payments.create' }] },
    { input: when({ arg: 'supplier.country', op: 'in', value: ['NL', 'DE'] }) },
    { input: when({ arg: 'n', op: 'nin', value: [1, 2.5, -3] }) },
    { input: when({ arg: 'ok', op: 'eq', value: true }) },
    { input: when({ arg: 'ok', op: 'ne', value: 'no' }) },
    { input: when({ arg: 'n', op: 'lte', value: 0 }) },
    { input: when({ arg: 'n', op: 'exists', value: false }) },
    { input: when({ arg: 'caf\u00e9.\ud83d\ude00', op: 'eq', value: 1 }) },
    { input: [{ action: 'pay*', effect: 'allow' }], known },
    { input: [{ action: ['invoices.read', 'payroll.*'], effect: 'allow' }], known },
    // What must be refused, each with the message that says where the fault is.
    { input: null },
    { input: {} },
    { input: 'allow everything' },
    { input: [null] },
    { input: ['allow'] },
    { input: [[]] },
    { input: [{}] },
    { input: [{ effect: 'allow' }] },
    { input: [{ action: 'a' }] },
    { input: [{ action: 'a', effect: 'permit' }] },
    { input: [{ action: 'a', effect: 'Allow' }] },
    { input: [{ action: 'a', effect: 'allow', whne: [] }] },
    { input: [{ action: 'a', effect: 'allow', zeta: 1, alpha: 2 }] },
    { input: [{ action: '', effect: 'allow' }] },
    { input: [{ action: [], effect: 'allow' }] },
    { input: [{ action: ['a', 7], effect: 'allow' }] },
    { input: [{ action: 'a*b', effect: 'allow' }] },
    { input: [{ action: 'a b', effect: 'allow' }] },
    { input: [{ action: '**', effect: 'allow' }] },
    { input: [{ action: 'a', effect: 'allow' }, { action: 'b', effect: 'allow', when: 'amount > 5' }] },
    { input: [{ action: 'a', effect: 'allow', note: 7 }] },
    { input: [{ action: 'a', effect: 'allow', note: 'x'.repeat(501) }] },
    { input: [{ action: 'a', effect: 'allow', note: '\ud83d\ude00'.repeat(500) }] },
    { input: when(null) },
    { input: when({ arg: 'n', op: 'gt' }) },
    { input: when({ arg: 'n', op: 'gt', value: '5' }) },
    { input: when({ arg: 'n', op: '>', value: 5 }) },
    { input: when({ arg: 'n', op: 'gt', value: 5, unless: true }) },
    { input: when({ op: 'gt', value: 5 }) },
    { input: when({ arg: '', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a..b', op: 'eq', value: 1 }) },
    { input: when({ arg: '.a', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a b', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a\u00a0b', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a\u0085b', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a\ufeffb', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a\u001cb', op: 'eq', value: 1 }) },
    { input: when({ arg: 'a\nb', op: 'eq', value: 1 }) },
    { input: when({ arg: 'x'.repeat(201), op: 'eq', value: 1 }) },
    { input: when({ arg: '\ud83d\ude00'.repeat(200), op: 'eq', value: 1 }) },
    { input: when({ arg: 7, op: 'eq', value: 1 }) },
    { input: when({ arg: 'n', op: 'eq', value: null }) },
    { input: when({ arg: 'n', op: 'eq', value: [1] }) },
    { input: when({ arg: 'n', op: 'in', value: [] }) },
    { input: when({ arg: 'n', op: 'in', value: 'NL' }) },
    { input: when({ arg: 'n', op: 'in', value: ['NL', 1] }) },
    { input: when({ arg: 'n', op: 'in', value: [true] }) },
    { input: when({ arg: 'n', op: 'exists', value: 'yes' }) },
    { input: when({ arg: 'n', op: 'exists', value: 1 }) },
    { input: [{ action: 'paymnts.create', effect: 'allow' }], known },
    { input: [{ action: ['invoices.read', 'payrol.*'], effect: 'allow' }], known },
    { input: Array.from({ length: 201 }, () => ({ action: 'a', effect: 'allow' })) },
    { input: [{ action: 'a', effect: 'allow', when: Array.from({ length: 21 }, () => ({ arg: 'n', op: 'gt', value: 1 })) }] },
  ];
  const limitInputs: Array<{ input: unknown; known?: string[] }> = [
    { input: undefined },
    { input: [] },
    { input: [{ max: 100, per: 'day' }] },
    { input: [{ action: 'payments.create', max: 2000.5, per: 'month', sum: 'amount', note: 'Monthly budget.' }] },
    { input: [{ action: ['payments.*', 'invoices.pay'], max: 0, per: 'grant' }] },
    { input: [{ max: 5, per: 'minute', action: null, sum: null, note: null }] },
    { input: [{ max: 0.000001, per: 'hour', sum: 'cost.total' }] },
    { input: [{ max: 9007199254740991, per: 'grant' }] },
    { input: [{ action: 'pay*', max: 1, per: 'day' }], known },
    { input: {} },
    { input: [null] },
    { input: [{}] },
    { input: [{ max: 5 }] },
    { input: [{ max: 5, per: 'week' }] },
    { input: [{ per: 'day' }] },
    { input: [{ max: '5', per: 'day' }] },
    { input: [{ max: -1, per: 'day' }] },
    { input: [{ max: 9007199254740992, per: 'day' }] },
    { input: [{ max: 2.5, per: 'day' }] },
    { input: [{ max: 0.0000001, per: 'day', sum: 'amount' }] },
    { input: [{ max: 1.0000001, per: 'day', sum: 'amount' }] },
    { input: [{ max: 5, per: 'day', sum: '' }] },
    { input: [{ max: 5, per: 'day', sum: 'a b' }] },
    { input: [{ max: 5, per: 'day', window: 'sliding' }] },
    { input: [{ action: 'paymnts.*', max: 1, per: 'day' }], known },
    { input: [{ action: [], max: 1, per: 'day' }] },
    { input: Array.from({ length: 51 }, () => ({ max: 1, per: 'day' })) },
  ];
  const options = (item: { known?: string[] }) => (item.known === undefined ? {} : { knownActions: new Set(item.known) });

  const book: Rule[] = checkRules([
    { action: ['invoices.read', 'transactions.categorise'], effect: 'allow' },
    { action: 'payments.create', effect: 'allow', when: [{ arg: 'currency', op: 'in', value: ['EUR', 'USD'] }] },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }], note: 'Payments above 500 need a person.' },
    { action: 'payments.create', effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 10000 }] },
    { action: 'payments.create', effect: 'deny', when: [{ arg: 'supplier.country', op: 'nin', value: ['NL', 'DE'] }, { arg: 'supplier.country', op: 'exists', value: true }], note: 'Only Dutch and German suppliers.' },
    { action: 'payroll.*', effect: 'deny', note: 'Payroll is off limits.' },
    { action: 'reports.*', effect: 'allow', when: [{ arg: 'draft', op: 'eq', value: true }] },
    { action: 'reports.*', effect: 'approve', when: [{ arg: 'draft', op: 'ne', value: true }] },
    { action: 'exports.run', effect: 'allow', when: [{ arg: 'rows', op: 'lte', value: 1000 }, { arg: 'format', op: 'eq', value: 'csv' }] },
    { action: 'notes.add', effect: 'allow', when: [{ arg: 'secret', op: 'exists', value: false }] },
    { action: 'levels.set', effect: 'allow', when: [{ arg: 'level', op: 'in', value: [1, 2, 3] }] },
    { action: 'levels.set', effect: 'deny', when: [{ arg: 'level', op: 'gte', value: 3 }, { arg: 'level', op: 'lt', value: 10 }] },
  ]);
  const calls: Array<[string, JsonObject]> = [
    ['invoices.read', {}],
    ['invoices.read', { anything: [1, 2] }],
    ['invoices.delete', {}],
    ['payments.create', { amount: 120, currency: 'EUR' }],
    ['payments.create', { amount: 500, currency: 'EUR' }],
    ['payments.create', { amount: 500.01, currency: 'USD' }],
    ['payments.create', { amount: 10000, currency: 'EUR' }],
    ['payments.create', { amount: 10000.01, currency: 'EUR' }],
    ['payments.create', { amount: 120, currency: 'GBP' }],
    ['payments.create', { amount: 120 }],
    ['payments.create', { currency: 'EUR' }],
    ['payments.create', { amount: '120', currency: 'EUR' }],
    ['payments.create', { amount: null, currency: 'EUR' }],
    ['payments.create', { amount: true, currency: 'EUR' }],
    ['payments.create', { amount: [120], currency: 'EUR' }],
    ['payments.create', { amount: 120, currency: 'EUR', supplier: { country: 'NL' } }],
    ['payments.create', { amount: 120, currency: 'EUR', supplier: { country: 'FR' } }],
    ['payments.create', { amount: 120, currency: 'EUR', supplier: { country: 31 } }],
    ['payments.create', { amount: 120, currency: 'EUR', supplier: 'NL' }],
    ['payments.create', { amount: 120, currency: 'EUR', supplier: {} }],
    ['payments.create', { amount: 900, currency: 'EUR', supplier: { country: 'FR' } }],
    ['payments.create', { amount: 0, currency: 'eur' }],
    ['payments.create', { amount: -5, currency: 'EUR' }],
    ['payroll.run', {}],
    ['payroll.', { draft: true }],
    ['payroll', {}],
    ['reports.build', { draft: true }],
    ['reports.build', { draft: false }],
    ['reports.build', {}],
    ['reports.build', { draft: 'true' }],
    ['reports.build', { draft: 1 }],
    ['exports.run', { rows: 1000, format: 'csv' }],
    ['exports.run', { rows: 1001, format: 'csv' }],
    ['exports.run', { rows: 10, format: 'xlsx' }],
    ['exports.run', { rows: 10 }],
    ['exports.run', { format: 'csv' }],
    ['exports.run', { rows: '10', format: 'xlsx' }],
    ['notes.add', {}],
    ['notes.add', { secret: null }],
    ['notes.add', { text: 'hello' }],
    ['levels.set', { level: 1 }],
    ['levels.set', { level: 1.0 }],
    ['levels.set', { level: 3 }],
    ['levels.set', { level: 10 }],
    ['levels.set', { level: '1' }],
    ['levels.set', { level: 2.5 }],
    ['levels.set', { level: true }],
    ['levels.set', { level: -0 }],
  ];
  return {
    about:
      'Rules and limits as people write them, the form they are stored in or the message they are refused with, ' +
      'and what a set of rules says about a call. "known" lists the actions the product has defined.',
    rules: ruleInputs.map((item) => ({ input: item.input === undefined ? null : item.input, ...(item.known === undefined ? {} : { known: item.known }), ...outcome(() => checkRules(item.input, options(item))) })),
    limits: limitInputs.map((item) => ({
      ...(item.input === undefined ? { absent: true } : { input: item.input }),
      ...(item.known === undefined ? {} : { known: item.known }),
      ...outcome(() => checkLimits(item.input, options(item))),
    })),
    evaluate: { rules: book, calls: calls.map(([action, args]) => ({ action, args, verdict: evaluateRules(book, action, args) })) },
  } as unknown as JsonObject;
}

// --------------------------------------------------------------- limits

function limits(): JsonObject {
  const stored: Limit[] = checkLimits([
    { max: 100, per: 'day' },
    { action: 'payments.create', max: 5, per: 'hour' },
    { action: ['payments.create', 'invoices.pay'], max: 2000.5, per: 'month', sum: 'amount' },
    { action: ['invoices.pay', 'payments.create', 'payments.create'], max: 1500, per: 'month', sum: 'amount' },
    { max: 3, per: 'minute' },
    { action: 'exports.*', max: 10, per: 'grant', sum: 'cost.total' },
    { action: '*', max: 50, per: 'day', note: 'A second daily cap, stricter than the first.' },
    { action: ['*', 'payments.create'], max: 0.5, per: 'grant', sum: 'risk' },
  ]);
  const time = '2026-12-11T09:05:59.999Z';
  const calls: Array<[string, JsonObject]> = [
    ['invoices.read', { risk: 0 }],
    ['payments.create', { amount: 199.99, risk: 0.1 }],
    ['payments.create', { amount: 0, risk: 0 }],
    ['payments.create', { amount: 0.0000001, risk: 0 }],
    ['payments.create', { amount: 1e21, risk: 0 }],
    ['payments.create', { risk: 0 }],
    ['payments.create', { amount: '5', risk: 0 }],
    ['payments.create', { amount: -1, risk: 0 }],
    ['payments.create', { amount: true, risk: 0 }],
    ['payments.create', { amount: 5 }],
    ['invoices.pay', { amount: 0.1, risk: 0.000001 }],
    ['exports.run', { cost: { total: 2.5 }, risk: 0 }],
    ['exports.run', { cost: 2.5, risk: 0 }],
    ['exports.run', { 'cost.total': 2.5, risk: 0 }],
  ];
  const plans = calls.map(([action, args]) => {
    const plan = planCharges(stored, action, args, time);
    return {
      action,
      args,
      plan: plan.ok
        ? { ok: true, charges: plan.charges.map((charge) => ({ ...charge, add: charge.add.toString(), max: charge.max.toString() })) }
        : plan,
    };
  });

  // A day in the life of the totals: charges added, a limit reached, a share given back, a new period.
  const live = new Set(stored.map(limitId));
  let counters: Counters = { '0123456789abcdef': { window: '2026-11', used: '7000000' } };
  const flow: JsonObject[] = [];
  const steps: Array<[string, string, JsonObject, 'add' | 'subtract']> = [
    [time, 'payments.create', { amount: 1000, risk: 0.2 }, 'add'],
    [time, 'payments.create', { amount: 400.25, risk: 0.2 }, 'add'],
    [time, 'payments.create', { amount: 100, risk: 0.1 }, 'add'],
    [time, 'payments.create', { amount: 400.25, risk: 0.2 }, 'subtract'],
    [time, 'payments.create', { amount: 100, risk: 0.1 }, 'add'],
    [time, 'payments.create', { amount: 1, risk: 0.000001 }, 'add'],
    ['2026-12-11T09:06:00.000Z', 'invoices.read', { risk: 0 }, 'add'],
    ['2026-12-11T10:00:00.000Z', 'payments.create', { amount: 399.000001, risk: 0 }, 'add'],
    ['2026-12-11T10:00:00.000Z', 'payments.create', { amount: 399, risk: 0 }, 'add'],
    ['2027-01-01T00:00:00.000Z', 'payments.create', { amount: 1500, risk: 0 }, 'add'],
    ['2027-01-01T00:00:00.000Z', 'payments.create', { amount: 2000, risk: 0 }, 'subtract'],
  ];
  for (const [at, action, args, what] of steps) {
    const plan = planCharges(stored, action, args, at);
    if (!plan.ok) throw new Error('the flow holds a call that cannot be measured');
    const before = counters;
    const exceeded = what === 'add' ? firstExceeded(counters, plan.charges) : undefined;
    if (what === 'subtract') counters = subtractCharges(counters, plan.charges);
    else if (exceeded === undefined) counters = addCharges(counters, plan.charges, live);
    flow.push({
      time: at,
      action,
      args,
      what,
      before,
      exceeded:
        exceeded === undefined
          ? null
          : { limit: exceeded.charge.limit, used: exceeded.used.toString(), message: limitMessage(stored[exceeded.charge.limit - 1] as Limit, exceeded.charge, exceeded.used) },
      after: counters,
    });
  }
  return {
    about:
      'Limits in stored form: the name each running total is kept under, the limit in words, what a call adds to each ' +
      '(in millionths), and how the totals move. In "flow" every step starts from the totals the step before left.',
    limits: stored.map((limit) => ({ limit, id: limitId(limit), description: describeLimit(limit) })),
    time,
    plans,
    flow,
  } as unknown as JsonObject;
}

// --------------------------------------------------------------- record

async function recordCases(): Promise<JsonObject> {
  const build = async (key: string | undefined, count: number, chain = '') => {
    const store = new MemoryStore();
    let time = Date.parse('2026-12-11T09:00:00.000Z');
    let id = 0;
    const log = new RecordLog({
      store,
      now: () => new Date((time += 1000)),
      onError: () => {},
      newId: (prefix) => `${prefix}${String(++id).padStart(4, '0')}`,
      ...(key === undefined ? {} : { key: new TextEncoder().encode(key) }),
    });
    for (let n = 1; n <= count; n++) {
      await log.append(chain, {
        type: n % 3 === 0 ? 'action.denied' : 'action.allowed',
        agent: 'agent-books',
        user: 'user-ada',
        ...(chain === '' ? {} : { tenant: chain }),
        action: 'invoices.read',
        input: { id: n, note: 'caf\u00e9 \ud83d\ude00', ratio: n / 8 },
        inputDigest: sha256(String(n)),
        ...(n % 3 === 0 ? { reason: { code: 'not_allowed', message: 'No rule of the grant allows "invoices.read".' } } : { grant: 'gr_0001', rule: 1 }),
      });
    }
    return (await store.read(chain, 1, 1000)) as JsonObject[];
  };
  const copy = (entries: JsonObject[]) => JSON.parse(JSON.stringify(entries)) as Array<Record<string, any>>;
  const secret = 'a secret that is long enough';
  const plainEntries = await build(undefined, 6);
  const signed = await build(secret, 4);
  const tenant = await build(undefined, 3, 'acme');
  const head = (entries: JsonObject[], seq: number) => ({ seq, hash: entries[seq - 1]?.hash as string });

  const cases: Array<{ name: string; entries: unknown[]; key?: string; options?: { expect?: unknown; after?: unknown } }> = [];
  const add = (name: string, entries: unknown[], extra: { key?: string; options?: { expect?: unknown; after?: unknown } } = {}) => cases.push({ name, entries, ...extra });

  add('an intact record', plainEntries);
  add('an empty record', []);
  add('an intact record of a tenant', tenant);
  add('an intact record, with a checkpoint of its last entry', plainEntries, { options: { expect: head(plainEntries, 6) } });
  add('an intact record, with a checkpoint from earlier', plainEntries, { options: { expect: head(plainEntries, 3) } });
  {
    const changed = copy(plainEntries);
    changed[2]!.action = 'invoices.delete';
    add('one field of an entry was changed', changed);
  }
  {
    const changed = copy(plainEntries);
    changed[1]!.input.ratio = 0.250001;
    add('a number inside an entry was changed', changed);
  }
  {
    const changed = copy(plainEntries);
    changed[3]!.extra = true;
    add('a field was added to an entry', changed);
  }
  {
    const changed = copy(plainEntries);
    delete changed[0]!.rule;
    add('a field was removed from an entry', changed);
  }
  add('an entry was removed from the middle', [...plainEntries.slice(0, 2), ...plainEntries.slice(3)]);
  add('the first entry was removed', plainEntries.slice(1));
  add('two entries were swapped', [plainEntries[0], plainEntries[2], plainEntries[1], ...plainEntries.slice(3)]);
  add('an entry appears twice', [...plainEntries.slice(0, 3), plainEntries[2], ...plainEntries.slice(3)]);
  add('entries were removed from the end, and nothing shows it', plainEntries.slice(0, 4));
  add('entries were removed from the end, and a checkpoint shows it', plainEntries.slice(0, 4), { options: { expect: head(plainEntries, 6) } });
  {
    // Someone with access to the store rewrites history and recomputes every hash. Only a checkpoint kept elsewhere shows it.
    const rewritten = copy(plainEntries);
    let prev = '0'.repeat(64);
    for (const entry of rewritten) {
      if (entry.seq === 2) entry.action = 'invoices.delete';
      entry.prev = prev;
      const { hash: _hash, ...body } = entry;
      entry.hash = sha256(canonicalize(body as Json));
      prev = entry.hash;
    }
    add('the record was rewritten with new hashes, and nothing shows it', rewritten);
    add('the record was rewritten with new hashes, and a checkpoint shows it', rewritten, { options: { expect: head(plainEntries, 6) } });
    add('the record was rewritten with new hashes, and an earlier checkpoint shows it', rewritten, { options: { expect: head(plainEntries, 3) } });
  }
  add('a slice from the middle, with nothing to tie it to', plainEntries.slice(2, 5));
  add('a slice from the middle, tied to the checkpoint before it', plainEntries.slice(2, 5), { options: { after: head(plainEntries, 2) } });
  add('a slice from the middle, with a checkpoint that does not fit', plainEntries.slice(2, 5), { options: { after: { seq: 2, hash: 'ab'.repeat(32) } } });
  add('a slice with a checkpoint from the wrong position', plainEntries.slice(2, 5), { options: { after: head(plainEntries, 1) } });
  add('entries of two records mixed', [...plainEntries.slice(0, 2), tenant[2]]);
  add('a signed record, checked with its key', signed, { key: secret });
  add('a signed record, checked with another key', signed, { key: 'another secret, just as long' });
  add('a signed record, checked without a key', signed);
  add('an unsigned record, checked with a key', plainEntries, { key: secret });
  {
    const downgraded = copy(signed);
    let prev = '0'.repeat(64);
    for (const entry of downgraded) {
      entry.alg = 'sha256';
      entry.prev = prev;
      const { hash: _hash, ...body } = entry;
      entry.hash = sha256(canonicalize(body as Json));
      prev = entry.hash;
    }
    add('a signed record rewritten as an unsigned one, checked with the key', downgraded, { key: secret });
  }
  add('things that are not entries', [plainEntries[0], null, 'entry', 42, [], {}]);
  {
    const odd = copy(plainEntries.slice(0, 2));
    odd[1]!.seq = '2';
    add('a position that is not a number', odd);
  }
  {
    const odd = copy(plainEntries.slice(0, 2));
    odd[1]!.hash = (odd[1]!.hash as string).toUpperCase();
    add('a hash in capital letters', odd);
  }
  {
    const odd = copy(plainEntries.slice(0, 2));
    odd[0]!.v = 2;
    add('an entry of a version this library does not know', odd);
  }
  {
    const many = copy(plainEntries);
    for (const entry of many) entry.user = 'someone-else';
    const more = copy(await build(undefined, 30));
    for (const entry of more) entry.user = 'someone-else';
    add('more problems than are listed', more);
  }

  return {
    about:
      'Lists of record entries and what checking them must report. "key" is the text of the key to check with; ' +
      '"options" may hold the checkpoints "expect" and "after".',
    cases: cases.map((item) => {
      const options: VerifyOptions = {};
      if (item.key !== undefined) options.key = item.key;
      if (item.options?.expect !== undefined) options.expect = item.options.expect as never;
      if (item.options?.after !== undefined) options.after = item.options.after as never;
      return { ...item, result: verifyEntries(item.entries, options) };
    }),
  } as unknown as JsonObject;
}

// ------------------------------------------------------------- scenarios

const ADA = { agentId: 'agent-books', userId: 'user-ada' };
const BY_ADA = { by: 'user-ada' };

const BOOKKEEPING: Scenario = {
  name: 'bookkeeping',
  about:
    'A bookkeeping product lets an agent work for a person: limits, approvals, changes to the grant, the off switch, ' +
    'expiry, and customers kept apart. Every answer, every record and all stored data must come out the same.',
  start: '2026-12-11T09:00:00.000Z',
  options: { approvalTtlSeconds: 3600, maxStoredInputBytes: 200 },
  actions: [
    { name: 'invoices.read' },
    { name: 'transactions.categorise' },
    { name: 'payments.create', redact: ['iban'], describe: 'Pay {to}' },
    {
      name: 'invoices.pay',
      args: { from: 'invoiceId', table: { 'inv-1': { amount: 300, supplier: 'acme' }, 'inv-2': { amount: 700.5, supplier: 'globex' } } },
      describe: 'Pay invoice {invoiceId}',
    },
    { name: 'payroll.run' },
  ],
  steps: [
    // Grants that must be refused, with the reason.
    { op: 'grants.create', input: { ...ADA, rules: [{ action: 'paymnts.create', effect: 'allow' }] } },
    { op: 'grants.create', input: { ...ADA, rules: [{ action: 'payments.create', effect: 'allow', when: [{ arg: 'amount', op: 'gt', value: '500' }] }] } },
    { op: 'grants.create', input: { ...ADA, rules: [], limits: [{ max: 2.5, per: 'day' }] } },
    {
      op: 'grants.create',
      as: 'grant',
      input: {
        ...ADA,
        label: 'Bookkeeping assistant',
        rules: [
          { action: ['invoices.read', 'transactions.categorise'], effect: 'allow' },
          { action: 'payments.create', effect: 'allow' },
          { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }], note: 'Payments above 500 need a person.' },
          { action: 'payments.create', effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 10000 }] },
          { action: 'invoices.pay', effect: 'allow', when: [{ arg: 'amount', op: 'lte', value: 500 }] },
          { action: 'invoices.pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
          { action: 'payroll.*', effect: 'deny', note: 'Payroll is off limits.' },
        ],
        limits: [
          { action: 'invoices.read', max: 3, per: 'day' },
          { action: ['payments.create', 'invoices.pay'], max: 2500, per: 'month', sum: 'amount', note: 'Monthly budget.' },
        ],
        expiresAt: '2027-01-31T00:00:00+01:00',
      },
    },
    { op: 'grants.create', input: { ...ADA, rules: [] } },
    { op: 'grants.get', id: { $ref: 'grant.id' } },
    { op: 'grants.find', principal: ADA },
    { op: 'grants.find', principal: { agentId: 'agent-other', userId: 'user-ada' } },

    // Reading, up to the daily limit.
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 1 } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read' }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: 'the open ones' }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 2 } } },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },

    // A small payment goes through. The account number is kept out of the record.
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 120.5, to: 'Acme Ltd', iban: 'NL91ABNA0417164300' } }, then: 'complete' },

    // A larger one waits for a person.
    { op: 'authorize', as: 'first', request: { principal: ADA, action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { to: 'Acme Ltd', amount: 900 } } },
    { op: 'approvals.list', query: { status: 'pending' } },
    { op: 'approvals.approve', id: { $ref: 'first.approval.id' }, options: { by: 'agent-books' } },
    { op: 'approvals.approve', id: 'ap_nope', options: BY_ADA },
    { op: 'approvals.approve', id: { $ref: 'first.approval.id' }, options: { by: 'user-ada', note: 'Checked against the invoice.' } },
    { op: 'approvals.reject', id: { $ref: 'first.approval.id' }, options: BY_ADA },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 900, to: 'Mallory' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' } }, then: { fail: 'The bank refused the payment.' } },
    { op: 'approvals.get', id: { $ref: 'first.approval.id' } },

    // The same call again needs a new yes. This time the person says no.
    { op: 'authorize', as: 'second', request: { principal: ADA, action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' } } },
    { op: 'approvals.get', id: { $ref: 'first.approval.id' } },
    { op: 'approvals.reject', id: { $ref: 'second.approval.id' }, options: { by: 'user-ada', note: 'Already paid.' } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 900, to: 'Acme Ltd' } } },

    // What the rules refuse, and what they cannot judge.
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 20000, to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 'a lot', to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: -50, to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payroll.run', input: { month: '2026-12' } } },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.delete', input: { id: 1 } } },
    { op: 'authorize', request: { principal: { agentId: 'agent-other', userId: 'user-ada' }, action: 'invoices.read' } },

    // Facts the product looks up: the amount of the invoice, not what the agent claims.
    { op: 'authorize', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-1' } }, then: 'release' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-1', amount: 1 } }, then: 'complete' },
    { op: 'authorize', as: 'invoice', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-2' } } },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-404' } } },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },

    // The monthly budget of 2500: 120.5 + 900 + 300 are used. Two payments of 500 more, and 179.5 fits exactly; a millionth more does not.
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 500, to: 'Acme Ltd' } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 500, to: 'Acme Ltd' } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 179.500001, to: 'Acme Ltd' } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 179.5, to: 'Acme Ltd' } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 0, to: 'Acme Ltd' } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 0.000001, to: 'Acme Ltd' } } },
    // A call that would need a person is not put to one when the budget has no room for it.
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 600, to: 'Acme Ltd' } } },
    // The invoice was asked about while there was room. A yes does not make room.
    { op: 'approvals.approve', id: { $ref: 'invoice.approval.id' }, options: BY_ADA },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-2' } } },
    { op: 'approvals.get', id: { $ref: 'invoice.approval.id' } },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },

    // Changing the grant keeps what was used. Raising the budget lets the approved invoice through.
    { op: 'grants.update', id: { $ref: 'grant.id' }, patch: { limits: [{ action: 'invoices.read', max: 3, per: 'day' }, { action: ['payments.create', 'invoices.pay'], max: 5000, per: 'month', sum: 'amount' }], label: null }, options: BY_ADA },
    { op: 'grants.update', id: { $ref: 'grant.id' }, patch: { rules: [{ action: 'invoices.read', effect: 'maybe' }] }, options: BY_ADA },
    { op: 'grants.update', id: 'gr_nope', patch: {}, options: BY_ADA },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.pay', input: { invoiceId: 'inv-2' } }, then: 'complete' },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },

    // A new day: reading works again. Inputs of every shape go into the record in one fixed form.
    { op: 'clock', set: '2026-12-12T00:00:00.000Z' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { z: [1, 1.5, 1e21, 1e-7, 0.30000000000000004, -0, 100.0], a: { '\u20ac': '\u00e9\ud83d\ude00', '': null, B: true, b: false }, text: 'tab\there "quoted" \\ \u2028' } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { attachment: 'x'.repeat(300) } }, then: 'complete' },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },

    // Pausing and resuming.
    { op: 'grants.suspend', id: { $ref: 'grant.id' }, options: { by: 'user-ada', reason: 'On holiday.' } },
    { op: 'grants.suspend', id: { $ref: 'grant.id' }, options: BY_ADA },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 3 } } },
    { op: 'grants.resume', id: { $ref: 'grant.id' }, options: BY_ADA },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 3 } }, then: 'complete' },

    // Requests run out of time, whether or not someone said yes.
    { op: 'authorize', as: 'third', request: { principal: ADA, action: 'payments.create', input: { amount: 700, to: 'Initech' } } },
    { op: 'clock', forward: 3599.999 },
    { op: 'approvals.get', id: { $ref: 'third.approval.id' } },
    { op: 'clock', forward: 0.001 },
    { op: 'approvals.approve', id: { $ref: 'third.approval.id' }, options: BY_ADA },
    { op: 'authorize', as: 'fourth', request: { principal: ADA, action: 'payments.create', input: { amount: 700, to: 'Initech' } } },
    { op: 'approvals.approve', id: { $ref: 'fourth.approval.id' }, options: BY_ADA },
    { op: 'clock', forward: 3600 },
    { op: 'authorize', as: 'fifth', request: { principal: ADA, action: 'payments.create', input: { amount: 700, to: 'Initech' } } },
    { op: 'authorize', as: 'sixth', request: { principal: ADA, action: 'payments.create', input: { amount: 701, to: 'Initech' } } },
    { op: 'approvals.approve', id: { $ref: 'sixth.approval.id' }, options: BY_ADA },
    { op: 'approvals.list' },

    // Other customers of the product are kept apart, each with a record of its own.
    { op: 'grants.create', as: 'acme', input: { ...ADA, tenantId: 'acme', rules: [{ action: '*', effect: 'allow' }, { action: 'payroll.*', effect: 'deny' }] }, options: { by: 'admin@acme' } },
    { op: 'grants.create', as: 'odd', input: { agentId: 'https://agents.example/books', userId: 'auth0|6501', tenantId: 'a/b%c', rules: [{ action: 'invoices.read', effect: 'approve' }], limits: [{ max: 1, per: 'grant' }] } },
    { op: 'authorize', request: { principal: { ...ADA, tenantId: 'acme' }, action: 'payments.create', input: { amount: 99999 } }, then: 'complete' },
    { op: 'authorize', request: { principal: { ...ADA, tenantId: 'acme' }, action: 'payroll.run' } },
    { op: 'authorize', request: { principal: { ...ADA, tenantId: 'globex' }, action: 'invoices.read' } },
    { op: 'authorize', as: 'oddCall', request: { principal: { agentId: 'https://agents.example/books', userId: 'auth0|6501', tenantId: 'a/b%c' }, action: 'invoices.read', input: { id: 1 } } },
    { op: 'approvals.approve', id: { $ref: 'oddCall.approval.id' }, options: { by: 'auth0|6501' } },
    { op: 'authorize', request: { principal: { agentId: 'https://agents.example/books', userId: 'auth0|6501', tenantId: 'a/b%c' }, action: 'invoices.read', input: { id: 1 } }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'https://agents.example/books', userId: 'auth0|6501', tenantId: 'a/b%c' }, action: 'invoices.read', input: { id: 2 } } },
    { op: 'grants.list' },
    { op: 'grants.list', query: { tenantId: 'acme' } },
    { op: 'grants.list', query: { agentId: 'agent-books', status: 'active' } },
    { op: 'approvals.list', query: { tenantId: 'a/b%c' } },
    { op: 'approvals.list', query: { grantId: { $ref: 'grant.id' }, status: 'approved' } },

    // The off switch.
    { op: 'record.checkpoint', as: 'before' },
    { op: 'grants.revoke', id: { $ref: 'grant.id' }, options: { by: 'user-ada', reason: 'No longer needed.' } },
    { op: 'grants.revoke', id: { $ref: 'grant.id' }, options: BY_ADA },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 4 } } },
    { op: 'authorize', request: { principal: ADA, action: 'payments.create', input: { amount: 701, to: 'Initech' } } },
    { op: 'approvals.get', id: { $ref: 'sixth.approval.id' } },
    { op: 'approvals.approve', id: { $ref: 'fifth.approval.id' }, options: BY_ADA },
    { op: 'grants.resume', id: { $ref: 'grant.id' }, options: BY_ADA },
    { op: 'grants.update', id: { $ref: 'grant.id' }, patch: { label: 'Back again' }, options: BY_ADA },

    // A new grant for the same agent starts from nothing, and ends on its date.
    { op: 'grants.create', as: 'again', input: { ...ADA, rules: [{ action: 'invoices.read', effect: 'allow' }], limits: [{ max: 2, per: 'grant' }], expiresAt: '2026-12-13T00:00:00Z' } },
    { op: 'grants.get', id: { $ref: 'grant.id' } },
    { op: 'grants.usage', id: { $ref: 'again.id' } },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 5 } }, then: 'complete' },
    { op: 'clock', set: '2026-12-12T23:59:59.999Z' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 6 } }, then: 'complete' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 7 } } },
    { op: 'clock', set: '2026-12-13T00:00:00.000Z' },
    { op: 'authorize', request: { principal: ADA, action: 'invoices.read', input: { id: 8 } } },
    { op: 'grants.create', as: 'third-grant', input: { ...ADA, rules: [{ action: 'invoices.read', effect: 'allow' }] } },

    // One agent, switched off everywhere at once.
    { op: 'grants.revokeAgent', agentId: 'agent-books', options: { by: 'security@books.example', reason: 'The agent was compromised.' } },
    { op: 'authorize', request: { principal: { ...ADA, tenantId: 'acme' }, action: 'invoices.read' } },
    { op: 'grants.list', query: { status: 'active' } },

    // Tidying up, and checking every record.
    { op: 'clock', forward: 7201 },
    { op: 'approvals.list' },
    { op: 'record.verify' },
    { op: 'record.verify', query: { expect: { $ref: 'before' } } },
    { op: 'record.verify', query: { tenantId: 'acme' } },
    { op: 'record.verify', query: { tenantId: 'a/b%c' } },
    { op: 'record.verify', query: { tenantId: 'globex' } },
    { op: 'record.verify', query: { tenantId: 'nobody' } },
    { op: 'record.read', query: { types: ['grant.revoked', 'approval.cancelled'], grantId: { $ref: 'grant.id' } } },
    { op: 'record.read', query: { agentId: 'agent-other' } },
    { op: 'record.read', query: { fromSeq: 3, limit: 2 } },
    { op: 'record.read', query: { since: '2026-12-13T00:00:00Z', until: '2026-12-13T00:00:00.001Z' } },
  ],
};

const SIGNED: Scenario = {
  name: 'signed',
  about: 'The same kind of work with a record that is signed with a key, and with no actions defined by the product.',
  start: '2027-02-28T22:59:30.000Z',
  options: { recordKey: 'a secret that is long enough' },
  actions: [],
  steps: [
    { op: 'grants.create', as: 'grant', input: { agentId: 'agent-1', userId: 'user-1', rules: [{ action: 'anything.at.all', effect: 'allow' }, { action: 'risky.*', effect: 'approve' }], limits: [{ max: 2, per: 'minute' }, { max: 3, per: 'hour' }] }, options: { by: 'admin-1' } },
    // Two a minute.
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' } },
    // A new minute and a new hour.
    { op: 'clock', forward: 30 },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' } },
    // Three an hour.
    { op: 'clock', forward: 60 },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' }, then: 'complete' },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all' } },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },
    // The next hour is also the next day and the next month.
    { op: 'clock', forward: 3540 },
    { op: 'authorize', as: 'risky', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'risky.thing', input: [1, 2, 3] } },
    { op: 'clock', forward: 86399.999 },
    { op: 'approvals.approve', id: { $ref: 'risky.approval.id' }, options: { by: 'user-1' } },
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'risky.thing', input: [1, 2, 3] }, then: 'complete' },
    // No input, spelled as null, is the same call as no input at all.
    { op: 'authorize', request: { principal: { agentId: 'agent-1', userId: 'user-1' }, action: 'anything.at.all', input: null }, then: 'complete' },
    { op: 'grants.usage', id: { $ref: 'grant.id' } },
    { op: 'record.verify' },
    { op: 'record.checkpoint' },
  ],
};

// ------------------------------------------------------------------ all

async function scenario(spec: Scenario): Promise<JsonObject> {
  const outcome = await runScenario(spec);
  if (outcome.problems.length > 0) throw new Error(`the scenario "${spec.name}" reported problems: ${outcome.problems.join('; ')}`);
  return {
    ...spec,
    steps: spec.steps.map((step, index) => ({ ...step, expect: outcome.results[index] as Json })),
    records: outcome.records,
    store: outcome.store,
  } as unknown as JsonObject;
}

/** Every vector file, by name. */
export async function buildVectors(): Promise<Record<string, JsonObject>> {
  return {
    'numbers.json': numbers(),
    'canonical.json': canonical(),
    'time.json': times(),
    'names.json': names(),
    'policy.json': policy(),
    'limits.json': limits(),
    'record.json': await recordCases(),
    'scenario-bookkeeping.json': await scenario(BOOKKEEPING),
    'scenario-signed.json': await scenario(SIGNED),
  };
}

/** The text of a vector file. Plain ASCII, so that no editor or tool can change what it says. */
export function vectorText(value: JsonObject): string {
  return JSON.stringify(value, null, 1).replace(/[\u007f-\uffff]/g, (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, '0')}`) + '\n';
}

if (process.argv[1] !== undefined && fileURLToPath(import.meta.url) === process.argv[1]) {
  mkdirSync(VECTORS_DIR, { recursive: true });
  for (const [name, value] of Object.entries(await buildVectors())) {
    writeFileSync(join(VECTORS_DIR, name), vectorText(value));
    console.log(`wrote ${join(VECTORS_DIR, name)}`);
  }
}
