import { randomBytes } from 'node:crypto';

import { LeashError } from './errors.js';
import type { Period, Principal } from './types.js';

// ------------------------------------------------------------------ time

const ISO_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const TIME_INPUT = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})$/;

// 0001-01-01T00:00:00.000Z and 9999-12-31T23:59:59.999Z, the range both libraries can hold.
const MIN_TIME = -62135596800000;
const MAX_TIME = 253402300799999;

/**
 * A moment as text, always in this one form: `2026-12-11T10:05:00.000Z`.
 * Two such texts sort in the order of the moments they name, so they can be
 * compared as plain strings.
 */
export function isoTime(date: Date): string {
  const time = date.getTime();
  // toISOString writes years outside 0000-9999 in a longer form, which would break the fixed shape.
  if (Number.isNaN(time) || time < MIN_TIME || time > MAX_TIME) {
    throw new LeashError('invalid_request', 'the time is not a valid date between the years 1 and 9999');
  }
  return date.toISOString();
}

/**
 * Reads a time someone passed in: a `Date`, or text such as
 * `2027-01-31T00:00:00Z` or `2027-01-31T09:30:00.5+01:00`. The text must name
 * its time zone. Fractions of a second beyond milliseconds are dropped.
 */
export function readTime(value: Date | string, what: string): string {
  if (value instanceof Date) return isoTime(value);
  const match = typeof value === 'string' ? TIME_INPUT.exec(value) : null;
  if (!match) {
    throw new LeashError(
      'invalid_request',
      `${what} must be a time with a time zone, such as 2027-01-31T00:00:00Z`,
    );
  }
  const [year, month, day, hour, minute] = [1, 2, 3, 4, 5].map((i) => Number(match[i])) as [
    number,
    number,
    number,
    number,
    number,
  ];
  const second = Number(match[6] ?? '0');
  const millisecond = Number((match[7] ?? '').padEnd(3, '0').slice(0, 3));
  const zone = match[8] as string;
  let offsetMinutes = 0;
  if (zone !== 'Z') {
    const offsetHours = Number(zone.slice(1, 3));
    const offsetRest = Number(zone.slice(4, 6));
    if (offsetHours > 23 || offsetRest > 59) {
      throw new LeashError('invalid_request', `${what} is not a valid time: ${value}`);
    }
    offsetMinutes = (zone.startsWith('-') ? -1 : 1) * (offsetHours * 60 + offsetRest);
  }
  const local = new Date(0);
  local.setUTCFullYear(year, month - 1, day);
  local.setUTCHours(hour, minute, second, millisecond);
  const valid =
    local.getUTCFullYear() === year &&
    local.getUTCMonth() === month - 1 &&
    local.getUTCDate() === day &&
    hour <= 23 &&
    minute <= 59 &&
    second <= 59;
  if (!valid || year < 1) {
    throw new LeashError('invalid_request', `${what} is not a valid time: ${value}`);
  }
  return isoTime(new Date(local.getTime() - offsetMinutes * 60000));
}

export function isIsoTime(value: unknown): value is string {
  return typeof value === 'string' && ISO_TIME.test(value);
}

/** The name of the period a moment falls in, such as `2026-12-11` for a day. Periods follow the UTC clock. */
export function windowKey(per: Period, time: string): string {
  switch (per) {
    case 'minute':
      return time.slice(0, 16);
    case 'hour':
      return time.slice(0, 13);
    case 'day':
      return time.slice(0, 10);
    case 'month':
      return time.slice(0, 7);
    case 'grant':
      return 'all';
  }
}

/** Adds seconds to a time. */
export function addSeconds(time: string, seconds: number): string {
  return isoTime(new Date(Date.parse(time) + seconds * 1000));
}

// ------------------------------------------------------------------- ids

/** A new id: the prefix, then 32 random hex digits. */
export function newId(prefix: string): string {
  return prefix + randomBytes(16).toString('hex');
}

const CONTROL = /[\u0000-\u001f\u007f]/;

/** Checks an id that came from outside: text, 1 to 200 characters, no control characters. */
export function checkId(value: unknown, what: string): string {
  if (typeof value !== 'string' || value === '') {
    throw new LeashError('invalid_request', `${what} must be a non-empty string`);
  }
  if (!value.isWellFormed() || CONTROL.test(value) || [...value].length > 200) {
    throw new LeashError('invalid_request', `${what} must be at most 200 characters, with no control characters`);
  }
  return value;
}

export function checkPrincipal(principal: Principal): Principal {
  if (typeof principal !== 'object' || principal === null) {
    throw new LeashError('invalid_request', 'principal must be an object with agentId and userId');
  }
  const checked: Principal = {
    agentId: checkId(principal.agentId, 'agentId'),
    userId: checkId(principal.userId, 'userId'),
  };
  if (principal.tenantId !== undefined && principal.tenantId !== null) {
    checked.tenantId = checkId(principal.tenantId, 'tenantId');
  }
  return checked;
}

// ---------------------------------------------------------- store keys

/** Makes an id safe to use as one part of a key, where `/` separates the parts. */
function part(id: string): string {
  return id.replace(/%/g, '%25').replace(/\//g, '%2F');
}

/**
 * Where things live in the store. The layout is part of the format: the
 * Python library uses the same keys, so both can work on one store.
 */
export const keys = {
  grant: (p: Principal) => `grant/${part(p.tenantId ?? '')}/${part(p.agentId)}/${part(p.userId)}`,
  grantsOfTenant: (tenantId: string) => `grant/${part(tenantId)}/`,
  grantsOfAgent: (tenantId: string, agentId: string) => `grant/${part(tenantId)}/${part(agentId)}/`,
  allGrants: 'grant/',
  grantId: (id: string) => `grant-id/${part(id)}`,
  usage: (grantId: string) => `usage/${part(grantId)}`,
  approval: (tenantId: string | undefined, grantId: string, digest: string) =>
    `approval/${part(tenantId ?? '')}/${part(grantId)}/${digest}`,
  approvalsOfGrant: (tenantId: string | undefined, grantId: string) =>
    `approval/${part(tenantId ?? '')}/${part(grantId)}/`,
  approvalsOfTenant: (tenantId: string) => `approval/${part(tenantId)}/`,
  allApprovals: 'approval/',
  approvalId: (id: string) => `approval-id/${part(id)}`,
};

// ------------------------------------------------------------------ misc

/** A copy of an object without the keys whose value is `undefined`. */
export function compact<T extends object>(object: T): T {
  const result: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(object)) {
    if (value !== undefined) result[key] = value;
  }
  return result as T;
}

/** An error as one line of text, at most 500 characters, for the record. */
export function errorText(error: unknown): string {
  let text: string;
  if (error instanceof Error) text = error.message || error.name;
  else if (typeof error === 'string') text = error;
  else {
    try {
      text = String(error);
    } catch {
      text = 'unknown error';
    }
  }
  text = text.toWellFormed();
  return [...text].length > 500 ? [...text].slice(0, 500).join('') + '\u2026' : text;
}

export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal?.removeEventListener('abort', done);
      resolve();
    }
    signal?.addEventListener('abort', done, { once: true });
  });
}
