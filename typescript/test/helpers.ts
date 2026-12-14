import assert from 'node:assert/strict';

import { LeashError, type LeashErrorCode } from '../src/errors.js';
import { Leash, type LeashOptions } from '../src/leash.js';
import { MemoryStore } from '../src/stores/memory.js';
import type { Store } from '../src/store.js';
import type { GrantInput, Principal, RecordEntry } from '../src/types.js';

export const AGENT = 'agent-books';
export const USER = 'user-ada';
export const WHO: Principal = { agentId: AGENT, userId: USER };

/** A clock that only moves when the test moves it. */
export class Clock {
  #time: number;

  constructor(start = '2026-12-11T09:00:00.000Z') {
    this.#time = Date.parse(start);
  }

  now = () => new Date(this.#time);

  set(time: string): void {
    this.#time = Date.parse(time);
  }

  forward(seconds: number): void {
    this.#time += seconds * 1000;
  }
}

export interface Kit {
  leash: Leash;
  store: Store;
  clock: Clock;
  errors: Array<{ error: unknown; context: string }>;
  /** All entries of the record, for the tenant given or for none. */
  entries: (tenantId?: string) => Promise<RecordEntry[]>;
  /** The types of all entries, in order. */
  types: (tenantId?: string) => Promise<string[]>;
}

/** A kit on a fresh store, with a clock the test controls and ids that count up. */
export function setup(options: Partial<LeashOptions> = {}): Kit {
  const store = options.store ?? new MemoryStore();
  const clock = new Clock();
  const errors: Kit['errors'] = [];
  let id = 0;
  const leash = new Leash({
    store,
    now: clock.now,
    ids: (prefix) => `${prefix}${String(++id).padStart(4, '0')}`,
    onError: (error, context) => errors.push({ error, context }),
    approvalPollMs: 10,
    ...options,
  });
  const entries = (tenantId?: string) => leash.record.read(tenantId === undefined ? {} : { tenantId });
  return { leash, store, clock, errors, entries, types: async (tenantId) => (await entries(tenantId)).map((entry) => entry.type) };
}

/** A bookkeeping grant: read freely, pay up to 500 alone, ask above that, never above 10,000, never touch payroll. */
export function bookkeeper(extra: Partial<GrantInput> = {}): GrantInput {
  return {
    agentId: AGENT,
    userId: USER,
    label: 'Bookkeeping assistant',
    rules: [
      { action: ['invoices.read', 'transactions.categorise'], effect: 'allow' },
      { action: 'payments.create', effect: 'allow' },
      { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }], note: 'Payments above 500 need a person.' },
      { action: 'payments.create', effect: 'deny', when: [{ arg: 'amount', op: 'gt', value: 10000 }] },
      { action: 'payroll.*', effect: 'deny', note: 'Payroll is off limits.' },
    ],
    ...extra,
  };
}

/** Asserts that the work fails with a `LeashError` of the given code. */
export async function fails(work: Promise<unknown> | (() => unknown), code: LeashErrorCode, message?: RegExp): Promise<void> {
  const check = (error: unknown) => {
    assert.ok(error instanceof LeashError, `a LeashError is expected, got ${String(error)}`);
    assert.equal(error.code, code, error.message);
    if (message !== undefined) assert.match(error.message, message);
    return true;
  };
  if (typeof work === 'function') {
    await assert.rejects(async () => work(), check);
  } else {
    await assert.rejects(work, check);
  }
}

/** A store that can be told to fail, to test what happens when the database is down. */
export class FlakyStore extends MemoryStore {
  /** Called before every operation; throw from it to make that operation fail. */
  before: (operation: string, target: string) => void = () => {};

  override async get(key: string) {
    this.before('get', key);
    return super.get(key);
  }

  override async put(key: string, value: Parameters<MemoryStore['put']>[1], expectedVersion: number) {
    this.before('put', key);
    return super.put(key, value, expectedVersion);
  }

  override async delete(key: string, expectedVersion: number) {
    this.before('delete', key);
    return super.delete(key, expectedVersion);
  }

  override async list(prefix: string) {
    this.before('list', prefix);
    return super.list(prefix);
  }

  override async append(chain: string, seq: number, entry: Parameters<MemoryStore['append']>[2]) {
    this.before('append', String(entry.type));
    return super.append(chain, seq, entry);
  }
}
