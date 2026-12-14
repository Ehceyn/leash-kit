import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { NotJsonError, callDigest, canonicalize, formatMicros, sha256, toJson, toMicros } from '../src/canonical.js';
import type { Json } from '../src/types.js';

describe('canonicalize', () => {
  it('sorts keys, drops spaces and writes each kind of value one way', () => {
    assert.equal(canonicalize({ b: 1, a: [true, false, null], c: { z: 'x', y: 2.5 } }), '{"a":[true,false,null],"b":1,"c":{"y":2.5,"z":"x"}}');
    assert.equal(canonicalize([]), '[]');
    assert.equal(canonicalize({}), '{}');
    assert.equal(canonicalize('text'), '"text"');
    assert.equal(canonicalize(null), 'null');
  });

  it('writes the example of RFC 8785, section 3.2.3', () => {
    const value = JSON.parse(`{
      "numbers": [333333333.33333329, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],
      "string": "\\u20ac$\\u000F\\u000aA'\\u0042\\u0022\\u005c\\\\\\"\\/",
      "literals": [null, true, false]
    }`) as Json;
    assert.equal(
      canonicalize(value),
      '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],"string":"\u20ac$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}',
    );
  });

  it('orders keys by UTF-16 code units, as RFC 8785 section 3.2.3 shows', () => {
    const value = { '\u20ac': 'Euro Sign', '\r': 'Carriage Return', '\ufb33': 'Hebrew Letter Dalet With Dagesh', '1': 'One', '\ud83d\ude00': 'Emoji: Grinning Face', '\u0080': 'Control', '\u00f6': 'Latin Small Letter O With Diaeresis' };
    assert.equal(
      canonicalize(value),
      '{"\\r":"Carriage Return","1":"One","\u0080":"Control","\u00f6":"Latin Small Letter O With Diaeresis",' +
        '"\u20ac":"Euro Sign","\ud83d\ude00":"Emoji: Grinning Face","\ufb33":"Hebrew Letter Dalet With Dagesh"}',
    );
  });

  it('writes numbers the way ECMAScript does', () => {
    const cases: Array<[number, string]> = [
      [0, '0'],
      [-0, '0'],
      [1, '1'],
      [-1.5, '-1.5'],
      [199.99, '199.99'],
      [1e21, '1e+21'],
      [1e20, '100000000000000000000'],
      [1e-6, '0.000001'],
      [1e-7, '1e-7'],
      [123456789012345680000, '123456789012345680000'],
      [5e-324, '5e-324'],
      [1.7976931348623157e308, '1.7976931348623157e+308'],
      [9007199254740991, '9007199254740991'],
      [0.1 + 0.2, '0.30000000000000004'],
    ];
    for (const [value, text] of cases) assert.equal(canonicalize(value), text);
  });

  it('escapes control characters and nothing else', () => {
    assert.equal(canonicalize('\u0000\u0008\u0009\u000a\u000c\u000d\u001f"\\/\u007f\u2028\u00e9\ud83d\udd11'), '"\\u0000\\b\\t\\n\\f\\r\\u001f\\"\\\\/\u007f\u2028\u00e9\ud83d\udd11"');
  });

  it('keeps a key named __proto__ like any other', () => {
    const value = JSON.parse('{"__proto__":{"x":1},"a":2}') as Json;
    assert.equal(canonicalize(value), '{"__proto__":{"x":1},"a":2}');
  });

  it('refuses what JSON cannot hold', () => {
    assert.throws(() => canonicalize(NaN), TypeError);
    assert.throws(() => canonicalize(Infinity), TypeError);
    assert.throws(() => canonicalize('\ud800'), TypeError);
    assert.throws(() => canonicalize({ '\udc00': 1 }), TypeError);
    assert.throws(() => canonicalize(undefined as unknown as Json), TypeError);
    assert.throws(() => canonicalize({ a: undefined } as unknown as Json), TypeError);
    assert.throws(() => canonicalize((() => 1) as unknown as Json), TypeError);
    const loop: Record<string, unknown> = {};
    loop.self = loop;
    assert.throws(() => canonicalize(loop as Json), TypeError);
  });
});

describe('toJson', () => {
  it('follows JSON.stringify for ordinary values', () => {
    const date = new Date('2026-12-11T10:00:00.000Z');
    const input = { a: 1, b: undefined, c: () => 1, d: Symbol('s'), e: [undefined, () => 1, 2], f: date, g: { toJSON: () => ({ inner: true }) }, h: NaN, i: -Infinity, j: null };
    assert.deepEqual(toJson(input), JSON.parse(JSON.stringify(input)));
    assert.deepEqual(toJson(input), { a: 1, e: [null, null, 2], f: '2026-12-11T10:00:00.000Z', g: { inner: true }, h: null, i: null, j: null });
    assert.equal(toJson(undefined), null);
  });

  it('takes a bigint when the number JSON writes for it reads back as that bigint, and refuses any other', () => {
    assert.deepEqual(toJson({ small: 42n, edge: 9007199254740991n, negative: -9007199254740991n }), { small: 42, edge: 9007199254740991, negative: -9007199254740991 });
    // The whole number that a JSON number text stands for: "1e+22", "-1000000000000000000".
    const whole = (text: string) => {
      const [mantissa = '', exponent = '0'] = text.split('e');
      const [integer = '', fraction = ''] = mantissa.split('.');
      return BigInt(integer + fraction) * 10n ** BigInt(Number(exponent) - fraction.length);
    };
    const kept: Array<[bigint, number]> = [
      [2n ** 53n, 9007199254740992],
      [2n ** 53n + 2n, 9007199254740994],
      [10n ** 18n, 1e18],
      [-(10n ** 18n), -1e18],
      // 2^60 is written 1152921504606847000, and that is the whole number which is kept.
      [1152921504606847000n, 2 ** 60],
      [123456789012345680000n, 1.2345678901234568e20],
      [10n ** 22n, 1e22],
      [10n ** 23n, 1e23],
      [17976931348623157n * 10n ** 292n, Number.MAX_VALUE],
    ];
    for (const [given, expected] of kept) {
      const made = toJson(given);
      assert.equal(made, expected, String(given));
      assert.equal(whole(JSON.stringify(made)), given, 'what is written reads back as what was given');
    }
    const refused = [2n ** 53n + 1n, -(2n ** 53n) - 1n, 10n ** 18n + 1n, 2n ** 60n, -(2n ** 60n), 2n ** 64n, 123456789012345683968n, BigInt(Number.MAX_VALUE), 10n ** 400n];
    for (const given of refused) {
      assert.throws(
        () => toJson({ id: [given] }),
        (error: unknown) => error instanceof NotJsonError && error.message === 'a number beyond what a JSON number holds exactly must be given as text',
        String(given),
      );
    }
    // So two different whole numbers never share a fingerprint: each number that is kept is written as itself.
    const texts = kept.map(([given]) => canonicalize(toJson({ id: given })));
    assert.equal(new Set(texts).size, texts.length);
  });

  it('repairs text that is not valid Unicode, in values and in keys', () => {
    assert.deepEqual(toJson({ ['k\ud800']: 'v\udc00x' }), { 'k\ufffd': 'v\ufffdx' });
  });

  it('copies a key named __proto__ without touching any prototype', () => {
    const input = JSON.parse('{"__proto__":{"polluted":true},"constructor":1}') as object;
    const result = toJson(input) as Record<string, unknown>;
    assert.deepEqual(Object.keys(result).sort(), ['__proto__', 'constructor']);
    assert.equal(Object.getPrototypeOf(result), Object.prototype);
    assert.equal(({} as Record<string, unknown>).polluted, undefined);
    assert.equal(canonicalize(result as Json), '{"__proto__":{"polluted":true},"constructor":1}');
  });

  it('refuses a value that contains itself', () => {
    const loop: Record<string, unknown> = { name: 'loop' };
    loop.self = loop;
    assert.throws(() => toJson(loop), /nested too deeply/);
    const list: unknown[] = [];
    list.push(list);
    assert.throws(() => toJson(list), /nested too deeply/);
  });

  it('does not share anything with its input', () => {
    const input = { list: [1, { a: 1 }] };
    const result = toJson(input) as { list: [number, { a: number }] };
    result.list[1].a = 2;
    assert.equal((input.list[1] as { a: number }).a, 1);
  });
});

describe('millionths', () => {
  it('reads a number the way it is written', () => {
    const cases: Array<[number, bigint]> = [
      [0, 0n],
      [-0, 0n],
      [1, 1_000_000n],
      [199.99, 199_990_000n],
      [0.1, 100_000n],
      [0.000001, 1n],
      [2_000_000, 2_000_000_000_000n],
      [1e21, 10n ** 27n],
      [9007199254740991, 9007199254740991n * 1_000_000n],
      [123.456789, 123_456_789n],
      [1.5, 1_500_000n],
      [100, 100_000_000n],
      [1e-6, 1n],
    ];
    for (const [value, micros] of cases) assert.equal(toMicros(value), micros, String(value));
  });

  it('rounds up what is finer than a millionth, so that nothing is ever counted as less than it is', () => {
    assert.equal(toMicros(0.0000001), 1n);
    assert.equal(toMicros(1.5e-7), 1n);
    assert.equal(toMicros(0.1 + 0.2), 300_001n);
    assert.equal(toMicros(1.0000005), 1_000_001n);
    assert.equal(toMicros(5e-324), 1n);
  });

  it('adds up exactly where floating point would drift', () => {
    assert.notEqual(0.1 + 0.2, 0.3);
    assert.equal(toMicros(0.1)! + toMicros(0.2)!, toMicros(0.3));
    let total = 0n;
    for (let i = 0; i < 1000; i++) total += toMicros(0.01)!;
    assert.equal(total, toMicros(10));
  });

  it('has no answer for a number that cannot be an amount', () => {
    assert.equal(toMicros(-1), undefined);
    assert.equal(toMicros(-0.000001), undefined);
    assert.equal(toMicros(NaN), undefined);
    assert.equal(toMicros(Infinity), undefined);
    assert.equal(toMicros('5' as unknown as number), undefined);
  });

  it('writes millionths back as a plain decimal', () => {
    assert.equal(formatMicros(0n), '0');
    assert.equal(formatMicros(1n), '0.000001');
    assert.equal(formatMicros(199_990_000n), '199.99');
    assert.equal(formatMicros(100_000_000n), '100');
    assert.equal(formatMicros(10n ** 27n), '1000000000000000000000');
    assert.equal(formatMicros(-1_500_000n), '-1.5');
  });
});

describe('callDigest', () => {
  it('is the SHA-256 of the canonical call', () => {
    const digest = callDigest('payments.create', { amount: 5 }, { amount: 5 });
    assert.equal(digest, sha256('{"action":"payments.create","args":{"amount":5},"input":{"amount":5}}'));
    assert.match(digest, /^[0-9a-f]{64}$/);
  });

  it('does not depend on the order of keys, and changes with every other difference', () => {
    const base = callDigest('a', { x: 1, y: 2 }, { x: 1, y: 2 });
    assert.equal(callDigest('a', { y: 2, x: 1 }, { y: 2, x: 1 }), base);
    assert.notEqual(callDigest('b', { x: 1, y: 2 }, { x: 1, y: 2 }), base);
    assert.notEqual(callDigest('a', { x: 1, y: 3 }, { x: 1, y: 2 }), base);
    assert.notEqual(callDigest('a', { x: 1, y: 2 }, { x: 1, y: 2, fact: true }), base);
    assert.notEqual(callDigest('a', { x: 1, y: '2' }, { x: 1, y: 2 }), base);
  });
});
