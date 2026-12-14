/**
 * The record: an append-only list of entries in which every entry carries the
 * hash of the one before it. Changing, removing or reordering an entry breaks
 * every hash after it, so an edit cannot go unnoticed by anyone who checks.
 *
 * The exact format is in spec/record-format.md.
 */
import { LeashError } from './errors.js';
import { canonicalize, hmacSha256, isObject, sha256, toJson } from './canonical.js';
import type { Store } from './store.js';
import type { Checkpoint, Json, JsonObject, RecordEntry, RecordType, VerifyProblem, VerifyResult } from './types.js';
import { compact, isoTime, newId, readTime, sleep } from './util.js';

/** What the first entry of a record carries where later entries carry the hash of the entry before. */
export const GENESIS = '0'.repeat(64);

const HASH = /^[0-9a-f]{64}$/;
const MAX_PROBLEMS = 20;
const PAGE = 500;

/** Turns the key someone configured into bytes. Text is read as UTF-8. */
export function readKey(key: string | Uint8Array | undefined): Uint8Array | undefined {
  if (key === undefined || key === null) return undefined;
  const bytes = typeof key === 'string' ? new TextEncoder().encode(key) : key;
  if (!(bytes instanceof Uint8Array) || bytes.length < 16) {
    throw new LeashError('invalid_request', 'the record key must be at least 16 bytes long. 32 random bytes is a good key');
  }
  return bytes;
}

/** The hash of an entry: over everything in it except the `hash` field itself. */
export function hashEntry(entry: JsonObject, key?: Uint8Array): string {
  const { hash: _hash, ...body } = entry;
  const text = canonicalize(body);
  return entry.alg === 'hmac-sha256' && key !== undefined ? hmacSha256(key, text) : sha256(text);
}

export interface VerifyOptions {
  /** The key the record was written with, if it was written with one. */
  key?: string | Uint8Array;
  /**
   * A checkpoint saved earlier. The check fails unless the record still holds
   * exactly that hash at that position, which proves that nothing up to there
   * was changed or removed since the checkpoint was taken.
   */
  expect?: Checkpoint;
  /**
   * When checking a slice that does not start at entry 1: the checkpoint of
   * the entry just before the slice. Without it the slice's link to what came
   * before is reported as unchecked.
   */
  after?: Checkpoint;
}

/**
 * Checks a list of entries, in order, as one chain.
 *
 * It recomputes every hash, checks that every entry points at the one before
 * it, and that the positions run 1, 2, 3 with no gaps. It can be run by
 * anyone who has the entries: an exported file is enough.
 *
 * What it cannot tell on its own is whether entries were cut off the end, or
 * whether the whole record was rewritten by someone who had the key. A saved
 * checkpoint (`expect`) settles both.
 */
export function verifyEntries(entries: Iterable<unknown>, options: VerifyOptions = {}): VerifyResult {
  const verifier = new Verifier(options);
  for (const entry of entries) verifier.add(entry);
  return verifier.finish();
}

/** A valid position in a record: a whole number from 1 to 2^53 - 1. */
function isPosition(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 1;
}

/** Reads a checkpoint that came from outside. A checkpoint that cannot be one is refused, not quietly never met. */
function readCheckpoint(value: unknown, what: string): Checkpoint | undefined {
  if (value === undefined || value === null) return undefined;
  if (isObject(value) && isPosition(value.seq) && typeof value.hash === 'string') {
    return { seq: value.seq, hash: value.hash };
  }
  throw new LeashError('invalid_request', `${what} must be a checkpoint: a position (seq) and a hash`);
}

/** Checks entries one at a time, so that a long record never has to be in memory at once. */
export class Verifier {
  readonly #key: Uint8Array | undefined;
  readonly #options: VerifyOptions;
  readonly #problems: VerifyProblem[] = [];
  #problemCount = 0;
  #chain: string | undefined;
  #checked = 0;
  #firstSeq = 0;
  #last: Checkpoint | undefined;
  #expectSeen = false;

  constructor(options: VerifyOptions = {}) {
    const expect = readCheckpoint(options.expect, 'expect');
    const after = readCheckpoint(options.after, 'after');
    this.#options = { ...(expect === undefined ? {} : { expect }), ...(after === undefined ? {} : { after }) };
    this.#key = readKey(options.key);
  }

  #problem(seq: number, problem: string): void {
    this.#problemCount += 1;
    if (this.#problems.length < MAX_PROBLEMS) this.#problems.push({ seq, problem });
  }

  add(value: unknown): void {
    this.#checked += 1;
    if (!isObject(value)) {
      this.#problem((this.#last?.seq ?? 0) + 1, 'the entry is not a JSON object');
      return;
    }
    const entry = value;
    const seq = entry.seq;
    const expectedSeq = this.#last === undefined ? undefined : this.#last.seq + 1;
    if (!isPosition(seq)) {
      this.#problem(expectedSeq ?? 0, 'the entry has no valid position ("seq")');
      return;
    }
    if (entry.v !== 1) this.#problem(seq, `the entry has an unknown format version (${JSON.stringify(entry.v)})`);
    if (typeof entry.chain !== 'string') this.#problem(seq, 'the entry does not say which record it belongs to ("chain")');
    if (typeof entry.hash !== 'string' || !HASH.test(entry.hash)) this.#problem(seq, 'the entry has no valid hash');
    if (typeof entry.prev !== 'string' || !HASH.test(entry.prev)) this.#problem(seq, 'the entry has no valid link to the entry before it');

    if (this.#last === undefined) {
      this.#firstSeq = seq;
      this.#chain = typeof entry.chain === 'string' ? entry.chain : undefined;
      if (seq === 1) {
        if (entry.prev !== GENESIS) this.#problem(seq, 'the first entry must not point at an earlier entry');
      } else if (this.#options.after === undefined) {
        this.#problem(seq, `the entries start at position ${seq}, so their link to the entries before them was not checked`);
      } else if (this.#options.after.seq !== seq - 1 || this.#options.after.hash !== entry.prev) {
        this.#problem(seq, 'the entry does not follow the checkpoint given as "after"');
      }
    } else {
      if (seq !== expectedSeq) {
        this.#problem(seq, `position ${expectedSeq} was expected here: an entry is missing, repeated or out of order`);
      }
      if (entry.prev !== this.#last.hash) {
        this.#problem(seq, 'the entry does not point at the entry before it: something was changed, removed or inserted');
      }
      if (entry.chain !== this.#chain) this.#problem(seq, 'the entry belongs to a different record');
    }

    if (this.#key !== undefined && entry.alg !== 'hmac-sha256') {
      // Without this, someone without the key could rewrite the record using plain hashes.
      this.#problem(seq, 'the entry is not signed with the key, although a key was given');
    } else if (this.#key === undefined && entry.alg === 'hmac-sha256') {
      this.#problem(seq, 'the entry is signed with a key, and no key was given to check it with');
    } else if (entry.alg !== 'sha256' && entry.alg !== 'hmac-sha256') {
      this.#problem(seq, `the entry uses an unknown hash method (${JSON.stringify(entry.alg)})`);
    } else {
      let actual: string | undefined;
      try {
        actual = hashEntry(entry, this.#key);
      } catch {
        this.#problem(seq, 'the entry cannot be hashed: it holds something that is not plain JSON');
      }
      if (actual !== undefined && actual !== entry.hash) {
        this.#problem(seq, 'the hash does not match the content: the entry was changed');
      }
    }

    const expect = this.#options.expect;
    if (expect !== undefined && seq === expect.seq) {
      this.#expectSeen = true;
      if (entry.hash !== expect.hash) {
        this.#problem(seq, 'the entry differs from the checkpoint: the record was rewritten after the checkpoint was taken');
      }
    }
    this.#last = { seq, hash: typeof entry.hash === 'string' ? entry.hash : '' };
  }

  finish(): VerifyResult {
    const expect = this.#options.expect;
    if (expect !== undefined && !this.#expectSeen) {
      const lastSeq = this.#last?.seq ?? 0;
      this.#problem(
        0,
        lastSeq < expect.seq
          ? `the record ends at position ${lastSeq}, before the checkpoint at ${expect.seq}: entries were removed from the end`
          : `the entries do not include the checkpoint's position ${expect.seq}`,
      );
    }
    if (this.#problemCount > this.#problems.length) {
      this.#problems.push({ seq: 0, problem: `${this.#problemCount - this.#problems.length} further problems are not listed` });
    }
    const result: VerifyResult = {
      ok: this.#problemCount === 0,
      chain: this.#chain ?? '',
      checked: this.#checked,
      firstSeq: this.#firstSeq,
      problems: this.#problems,
    };
    if (this.#last !== undefined) result.head = this.#last;
    return result;
  }
}

/** The fields of a new entry that the caller chooses. The rest are filled in when it is added. */
export type EntryFields = Omit<RecordEntry, 'v' | 'chain' | 'seq' | 'id' | 'time' | 'prev' | 'alg' | 'hash'> & {
  type: RecordType;
};

export interface RecordQuery {
  /** Whose record to read. Leave out when the product has no tenants. */
  tenantId?: string;
  /** Start at this position. Default 1. */
  fromSeq?: number;
  /** Return at most this many entries. */
  limit?: number;
  /** Only entries about this agent. */
  agentId?: string;
  /** Only entries about this grant. */
  grantId?: string;
  /** Only entries of these types. */
  types?: RecordType[];
  /** Only entries at or after this time. A `Date`, or an ISO 8601 time with a time zone. */
  since?: Date | string;
  /** Only entries before this time. */
  until?: Date | string;
}

export interface RecordLogOptions {
  store: Store;
  key?: Uint8Array;
  now: () => Date;
  newId?: (prefix: string) => string;
  onRecord?: (entry: RecordEntry) => void;
  onError: (error: unknown, context: string) => void;
}

/** The record of one store: adding entries, reading them back and checking them. */
export class RecordLog {
  readonly #store: Store;
  readonly #key: Uint8Array | undefined;
  readonly #now: () => Date;
  readonly #newId: (prefix: string) => string;
  readonly #onRecord: ((entry: RecordEntry) => void) | undefined;
  readonly #onError: (error: unknown, context: string) => void;

  constructor(options: RecordLogOptions) {
    this.#store = options.store;
    this.#key = options.key;
    this.#now = options.now;
    this.#newId = options.newId ?? newId;
    this.#onRecord = options.onRecord;
    this.#onError = options.onError;
  }

  /**
   * Adds an entry to the end of a chain. Used by the kit itself; a product
   * has no reason to call it.
   * @internal
   */
  async append(chain: string, fields: EntryFields): Promise<RecordEntry> {
    const alg = this.#key === undefined ? 'sha256' : 'hmac-sha256';
    const id = this.#newId('ev_');
    for (let attempt = 0; attempt < 100; attempt++) {
      const head = await this.#store.head(chain);
      let seq = 1;
      let prev = GENESIS;
      if (head !== undefined) {
        if (!isPosition(head.seq) || typeof head.hash !== 'string') {
          throw new LeashError('store', 'the last entry of the record is not in the expected form');
        }
        seq = head.seq + 1;
        prev = head.hash;
      }
      const body = toJson(compact({ v: 1, chain, seq, id, time: isoTime(this.#now()), ...fields, prev, alg })) as JsonObject;
      const entry = { ...body, hash: hashEntry(body, this.#key) } as unknown as RecordEntry;
      if (await this.#store.append(chain, seq, entry as unknown as JsonObject)) {
        if (this.#onRecord !== undefined) {
          try {
            this.#onRecord(entry);
          } catch (error) {
            this.#onError(error, 'onRecord');
          }
        }
        return entry;
      }
      // Another writer took this position. Look again, after a short pause that grows with each try.
      if (attempt > 2) await sleep(Math.min(50, attempt) * Math.random());
    }
    throw new LeashError('conflict', 'could not add to the record: too many writers at once. Nothing was recorded');
  }

  /** The last entry's position and hash. Save it somewhere the record's keeper cannot reach, and pass it to `verify` later. */
  async checkpoint(query: { tenantId?: string } = {}): Promise<Checkpoint | undefined> {
    const head = await this.#store.head(query.tenantId ?? '');
    if (head === undefined) return undefined;
    return { seq: head.seq as number, hash: head.hash as string };
  }

  /** Entries in order, oldest first. */
  async read(query: RecordQuery = {}): Promise<RecordEntry[]> {
    const result: RecordEntry[] = [];
    for await (const entry of this.entries(query)) result.push(entry);
    return result;
  }

  /** Entries in order, one at a time, without loading the whole record. */
  async *entries(query: RecordQuery = {}): AsyncGenerator<RecordEntry> {
    const chain = query.tenantId ?? '';
    const types = query.types === undefined ? undefined : new Set<string>(query.types);
    const since = query.since === undefined ? undefined : readTime(query.since, 'since');
    const until = query.until === undefined ? undefined : readTime(query.until, 'until');
    const limit = query.limit ?? Infinity;
    if (!(limit > 0)) return;
    let found = 0;
    let seq = Math.max(1, query.fromSeq ?? 1);
    for (;;) {
      const page = await this.#store.read(chain, seq, PAGE);
      for (const item of page) {
        const entry = item as unknown as RecordEntry;
        if (query.agentId !== undefined && entry.agent !== query.agentId) continue;
        if (query.grantId !== undefined && entry.grant !== query.grantId) continue;
        if (types !== undefined && !types.has(entry.type)) continue;
        if (since !== undefined && !(entry.time >= since)) continue;
        if (until !== undefined && !(entry.time < until)) continue;
        yield entry;
        found += 1;
        if (found >= limit) return;
      }
      if (page.length < PAGE) return;
      seq += page.length;
    }
  }

  /**
   * Checks the whole record of one tenant, as stored. See `verifyEntries` for
   * what is checked and what a checkpoint adds.
   */
  async verify(query: { tenantId?: string; expect?: Checkpoint } = {}): Promise<VerifyResult> {
    const chain = query.tenantId ?? '';
    const options: VerifyOptions = {};
    if (this.#key !== undefined) options.key = this.#key;
    if (query.expect !== undefined) options.expect = query.expect;
    const verifier = new Verifier(options);
    let seq = 1;
    for (;;) {
      const page = await this.#store.read(chain, seq, PAGE);
      for (const entry of page) verifier.add(entry);
      if (page.length < PAGE) break;
      seq += page.length;
    }
    const result = verifier.finish();
    result.chain = chain;
    return result;
  }

  /**
   * The record as text, one entry per line (JSON Lines), ready to hand to an
   * auditor. The lines are in canonical form, so the file can be checked with
   * `leash-kit verify`, or with any implementation of the format.
   */
  async *export(query: { tenantId?: string } = {}): AsyncGenerator<string> {
    const chain = query.tenantId ?? '';
    let seq = 1;
    for (;;) {
      const page = await this.#store.read(chain, seq, PAGE);
      for (const entry of page) yield canonicalize(entry as Json) + '\n';
      if (page.length < PAGE) return;
      seq += page.length;
    }
  }

  /** The tenants that have a record. "" stands for the record of a product without tenants. */
  async tenants(): Promise<string[]> {
    return this.#store.chains();
  }
}
