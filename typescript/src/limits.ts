/**
 * The limits of a grant: working out what one call costs against each limit,
 * and keeping the running totals.
 *
 * Totals are kept in millionths as whole numbers, so that adding amounts such
 * as 0.10 and 0.20 never drifts. Periods follow the UTC clock: a daily limit
 * starts again at 00:00 UTC.
 */
import { LeashError } from './errors.js';
import { canonicalize, formatMicros, isObject, sha256, toMicros, type Micros } from './canonical.js';
import { patternMatches, readSummand } from './policy.js';
import { windowKey } from './util.js';
import type { JsonObject, Limit } from './types.js';

/**
 * The name a limit's running total is kept under. It depends on what the
 * limit measures (which actions, over which period, counting calls or adding
 * up an argument) and not on `max`, so raising or lowering a limit keeps the
 * total so far.
 */
export function limitId(limit: Limit): string {
  const action = [...new Set(limit.action)].sort();
  return sha256(canonicalize({ action, per: limit.per, sum: limit.sum ?? null })).slice(0, 16);
}

/** A limit in words: "at most 100 actions per day (UTC)". */
export function describeLimit(limit: Limit): string {
  const everything = limit.action.includes('*');
  const names = limit.action.map((pattern) => `"${pattern}"`).join(', ');
  const period = {
    minute: 'per minute',
    hour: 'per hour',
    day: 'per day (UTC)',
    month: 'per month (UTC)',
    grant: 'over the life of the grant',
  }[limit.per];
  const max = formatMicros(toMicros(limit.max) ?? 0n);
  if (limit.sum === undefined) {
    const actions = max === '1' ? 'action' : 'actions';
    return everything ? `at most ${max} ${actions} ${period}` : `at most ${max} ${actions} matching ${names} ${period}`;
  }
  return everything
    ? `a total "${limit.sum}" of at most ${max} ${period}`
    : `a total "${limit.sum}" of at most ${max} ${period} for actions matching ${names}`;
}

/** What one call adds to one limit. */
export interface Charge {
  /** The position of the limit in the grant, counting from 1. */
  limit: number;
  id: string;
  window: string;
  add: Micros;
  max: Micros;
}

export type ChargePlan =
  | { ok: true; charges: Charge[] }
  | { ok: false; limit: number; message: string };

const ONE: Micros = 1_000_000n;

/**
 * Works out what a call adds to each limit that covers it.
 *
 * A limit that adds up an argument needs that argument to be a number that is
 * zero or more. If it is missing, negative or not a number the call cannot be
 * measured, and the plan says so; the call is then refused.
 */
export function planCharges(limits: readonly Limit[], action: string, args: JsonObject, time: string): ChargePlan {
  const charges = new Map<string, Charge>();
  for (const [index, limit] of limits.entries()) {
    if (!limit.action.some((pattern) => patternMatches(pattern, action))) continue;
    const position = index + 1;
    let add = ONE;
    if (limit.sum !== undefined) {
      const value = readSummand(args, limit.sum);
      const micros = typeof value === 'number' ? toMicros(value) : undefined;
      if (micros === undefined) {
        return {
          ok: false,
          limit: position,
          message:
            `Limit ${position} of the grant adds up "${limit.sum}", which must be a number that is zero or more. ` +
            'It is missing or not such a number, so the call was refused.',
        };
      }
      add = micros;
    }
    const max = toMicros(limit.max) ?? 0n;
    const id = limitId(limit);
    const same = charges.get(id);
    // Two limits that measure the same thing share one total. The stricter one decides.
    if (same === undefined || max < same.max) {
      charges.set(id, { limit: position, id, window: windowKey(limit.per, time), add, max });
    }
  }
  return { ok: true, charges: [...charges.values()] };
}

/** The running totals of one grant, as stored: for each limit, the period it is in and what was used in it. */
export type Counters = Record<string, { window: string; used: string }>;

/** Reads the stored totals. Throws if the store returned something else. */
export function readCounters(value: unknown): Counters {
  if (value === undefined) return {};
  const counters = isObject(value) ? value.counters : undefined;
  if (!isObject(counters)) throw new LeashError('store', 'the stored usage of a grant is not in the expected form');
  const result: Counters = {};
  for (const [id, counter] of Object.entries(counters)) {
    if (
      !/^[0-9a-f]{16}$/.test(id) ||
      !isObject(counter) ||
      typeof counter.window !== 'string' ||
      typeof counter.used !== 'string' ||
      !/^\d{1,40}$/.test(counter.used)
    ) {
      throw new LeashError('store', 'the stored usage of a grant is not in the expected form');
    }
    result[id] = { window: counter.window, used: counter.used };
  }
  return result;
}

/** What has been used of a limit in the period the charge falls in. */
export function usedIn(counters: Counters, charge: { id: string; window: string }): Micros {
  const counter = counters[charge.id];
  return counter !== undefined && counter.window === charge.window ? BigInt(counter.used) : 0n;
}

/** The first charge that would take its limit over the maximum, if any. */
export function firstExceeded(counters: Counters, charges: readonly Charge[]): { charge: Charge; used: Micros } | undefined {
  for (const charge of charges) {
    const used = usedIn(counters, charge);
    if (used + charge.add > charge.max) return { charge, used };
  }
  return undefined;
}

/** The totals after the charges are added. Totals of limits the grant no longer has are dropped. */
export function addCharges(counters: Counters, charges: readonly Charge[], liveIds: ReadonlySet<string>): Counters {
  const next: Counters = {};
  for (const [id, counter] of Object.entries(counters)) {
    if (liveIds.has(id)) next[id] = counter;
  }
  for (const charge of charges) {
    next[charge.id] = { window: charge.window, used: (usedIn(next, charge) + charge.add).toString() };
  }
  return next;
}

/** The totals after the charges are taken back. A total never goes below zero. */
export function subtractCharges(counters: Counters, charges: readonly Charge[]): Counters {
  const next: Counters = { ...counters };
  for (const charge of charges) {
    const counter = next[charge.id];
    if (counter === undefined || counter.window !== charge.window) continue;
    const used = BigInt(counter.used) - charge.add;
    next[charge.id] = { window: charge.window, used: (used < 0n ? 0n : used).toString() };
  }
  return next;
}

/** The refusal in words when a limit is reached. */
export function limitMessage(limit: Limit, charge: Charge, used: Micros): string {
  return (
    `Limit ${charge.limit} of the grant is reached: ${describeLimit(limit)}. ` +
    `Used so far: ${formatMicros(used)}. This call needs ${formatMicros(charge.add)}.`
  );
}
