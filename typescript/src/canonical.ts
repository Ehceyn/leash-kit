import { createHash, createHmac } from 'node:crypto';

import type { Json, JsonObject } from './types.js';

/** The largest whole number a JSON number holds exactly: 2^53 - 1. */
export const MAX_SAFE_INTEGER = Number.MAX_SAFE_INTEGER;

const MAX_DEPTH = 64;

/**
 * A value that cannot be read or written as JSON. The message is the kit's
 * own and says nothing about the value, so it is safe to show to an agent.
 */
export class NotJsonError extends TypeError {}

/** A number that a JSON number does not hold exactly. */
export class NumberNotJsonError extends NotJsonError {
  constructor() {
    super('a number beyond what a JSON number holds exactly must be given as text');
  }
}

/** Replaces half of a surrogate pair that stands alone, which no JSON text may contain, with U+FFFD. */
function wellFormed(text: string): string {
  return text.isWellFormed() ? text : text.toWellFormed();
}

export function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Sets a key without ever touching the prototype, so that a key named `__proto__` is stored like any other. */
function setKey(target: JsonObject, key: string, value: Json): void {
  Object.defineProperty(target, key, { value, enumerable: true, writable: true, configurable: true });
}

/**
 * Turns any value into plain JSON, the way `JSON.stringify` would, so that it
 * can be stored, shown to a person and hashed.
 *
 * - A number that is not finite becomes `null`.
 * - A `bigint` becomes a number when the number JSON writes for it reads back as
 *   exactly that whole number (2^53 does, 2^53 + 1 does not). Any other is
 *   refused: give it as text.
 * - `undefined`, functions and symbols are dropped from objects and become `null` in lists.
 * - An object with a `toJSON` method (a `Date`, for example) is replaced by what it returns.
 * - Text is repaired so that it is valid Unicode.
 *
 * Throws a `NotJsonError` (a `TypeError`) for such a `bigint`, and for a value
 * nested more than 64 levels deep, which includes any value that contains
 * itself.
 */
export function toJson(value: unknown): Json {
  return convert(value, 0);
}

function convert(value: unknown, depth: number): Json {
  if (depth > MAX_DEPTH) throw new NotJsonError('the value is nested too deeply, or contains itself');
  if (value === null || value === undefined) return null;
  switch (typeof value) {
    case 'boolean':
      return value;
    case 'number':
      return Number.isFinite(value) ? value : null;
    case 'string':
      return wellFormed(value);
    case 'bigint': {
      // Kept when the number that JSON writes for it reads back as exactly this whole number.
      // Any other would be recorded, fingerprinted and judged as a number it is not.
      const nearest = Number(value);
      const size = value < 0n ? -value : value;
      if (Number.isFinite(nearest) && toMicros(Math.abs(nearest)) === size * 1_000_000n) return nearest;
      throw new NumberNotJsonError();
    }
    case 'object':
      break;
    default:
      return null; // functions and symbols
  }
  const object = value as { toJSON?: unknown };
  if (typeof object.toJSON === 'function') {
    return convert((object.toJSON as () => unknown).call(object), depth + 1);
  }
  if (Array.isArray(value)) {
    return value.map((item) => convert(item, depth + 1));
  }
  const result: JsonObject = {};
  for (const key of Object.keys(value)) {
    const item = (value as Record<string, unknown>)[key];
    if (item === undefined || typeof item === 'function' || typeof item === 'symbol') continue;
    setKey(result, wellFormed(key), convert(item, depth + 1));
  }
  return result;
}

/**
 * Writes a JSON value in its one canonical form (RFC 8785, the JSON
 * Canonicalization Scheme): keys sorted, no spaces, numbers and text written
 * in a single fixed way. Two equal values always give the same text, in this
 * library and in the Python one, which is what makes the hashes comparable.
 *
 * Throws a `TypeError` for a value that is not plain JSON. Pass values
 * through `toJson` first.
 */
export function canonicalize(value: Json): string {
  return write(value, 0);
}

function write(value: unknown, depth: number): string {
  if (depth > MAX_DEPTH) throw new NotJsonError('the value is nested too deeply, or contains itself');
  if (value === null) return 'null';
  switch (typeof value) {
    case 'boolean':
      return value ? 'true' : 'false';
    case 'number':
      if (!Number.isFinite(value)) throw new NotJsonError('a number that is not finite cannot be written as JSON');
      // JSON.stringify writes numbers exactly as RFC 8785 requires, and -0 as 0.
      return JSON.stringify(value);
    case 'string':
      if (!value.isWellFormed()) throw new NotJsonError('text with half a surrogate pair cannot be written as JSON');
      return JSON.stringify(value);
    case 'object':
      break;
    default:
      throw new NotJsonError(`a ${typeof value} cannot be written as JSON`);
  }
  if (Array.isArray(value)) {
    return '[' + value.map((item) => write(item, depth + 1)).join(',') + ']';
  }
  // The default sort compares UTF-16 code units, which is the order RFC 8785 asks for.
  const keys = Object.keys(value as object).sort();
  const members = keys.map((key) => {
    if (!key.isWellFormed()) throw new NotJsonError('a key with half a surrogate pair cannot be written as JSON');
    return JSON.stringify(key) + ':' + write((value as Record<string, unknown>)[key], depth + 1);
  });
  return '{' + members.join(',') + '}';
}

/** SHA-256 of a text, as 64 lowercase hex digits. */
export function sha256(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

/** HMAC-SHA-256 of a text, as 64 lowercase hex digits. */
export function hmacSha256(key: Uint8Array, text: string): string {
  return createHmac('sha256', key).update(text, 'utf8').digest('hex');
}

/**
 * The fingerprint of one call: the action, the input the agent sent and what
 * the rules saw. An approval is tied to this fingerprint, so it cannot be
 * spent on a call that differs in any way.
 */
export function callDigest(action: string, input: Json, args: JsonObject): string {
  return sha256(canonicalize({ action, args, input }));
}

// ------------------------------------------------------- exact decimals

/**
 * A count or an amount, in millionths, as a whole number. Limits are added up
 * in this unit so that 0.1 + 0.2 is exactly 0.3.
 */
export type Micros = bigint;

const SCALE = 6;

/**
 * Converts a number to millionths, reading it the way it is written: 199.99
 * is exactly 199990000. A number with more than six decimal places is rounded
 * up. Returns `undefined` for a number that is negative or not finite.
 */
export function toMicros(value: number): Micros | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return undefined;
  if (value === 0) return 0n;
  // The shortest text that reads back as this number: "199.99", "1e+21", "1.5e-7".
  const text = JSON.stringify(value);
  const [mantissa = '', exponentText] = text.split('e');
  const exponent = exponentText === undefined ? 0 : Number(exponentText);
  const [whole = '', fraction = ''] = mantissa.split('.');
  const digits = whole + fraction;
  // The decimal point sits after `point` digits. It may lie before or beyond them.
  const point = whole.length + exponent;
  let integerPart: string;
  let fractionPart: string;
  if (point <= 0) {
    integerPart = '0';
    fractionPart = '0'.repeat(-point) + digits;
  } else if (point >= digits.length) {
    integerPart = digits + '0'.repeat(point - digits.length);
    fractionPart = '';
  } else {
    integerPart = digits.slice(0, point);
    fractionPart = digits.slice(point);
  }
  const kept = fractionPart.slice(0, SCALE).padEnd(SCALE, '0');
  const dropped = fractionPart.slice(SCALE);
  let micros = BigInt(integerPart + kept);
  if (/[1-9]/.test(dropped)) micros += 1n;
  return micros;
}

/** Writes millionths as an ordinary decimal: 199990000 gives "199.99". */
export function formatMicros(micros: Micros): string {
  const negative = micros < 0n;
  const digits = (negative ? -micros : micros).toString().padStart(SCALE + 1, '0');
  const whole = digits.slice(0, -SCALE);
  const fraction = digits.slice(-SCALE).replace(/0+$/, '');
  return (negative ? '-' : '') + whole + (fraction === '' ? '' : '.' + fraction);
}

/** Millionths as a plain number, for display. */
export function microsToNumber(micros: Micros): number {
  return Number(formatMicros(micros));
}
