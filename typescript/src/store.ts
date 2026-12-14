import type { JsonObject } from './types.js';

/** One thing in the store: its key, its value, and a version that changes on every write. */
export interface StoredItem {
  key: string;
  value: JsonObject;
  version: number;
}

/**
 * Where the kit keeps its state. Eight small operations, so that it can sit on
 * whatever database the product already uses.
 *
 * The store holds two things:
 *
 * 1. **Items**: values under keys, each with a version. A write names the
 *    version it expects and fails if the item has changed since. The kit
 *    builds everything that must not go wrong under load (limits, approvals
 *    used once, the off switch) on that one guarantee.
 * 2. **The record**: for each chain, entries numbered 1, 2, 3 and so on. An
 *    entry can only be added at the next free number, and is never changed.
 *
 * Rules an implementation must keep. `checkStore` in `leash-kit/testing`
 * checks them:
 *
 * - A version is a whole number above 0. A key never gets the same version
 *   twice, also not after it was deleted and written again.
 * - `put`, `delete` and `append` take effect completely or not at all, also
 *   when several processes call them at the same moment.
 * - Values come back equal to what was written. The store must not share
 *   objects with its caller: return copies.
 */
export interface Store {
  /** The item under a key, or `undefined`. */
  get(key: string): Promise<StoredItem | undefined>;

  /**
   * Writes a value if the item's version is still `expectedVersion`. Pass 0 to
   * say "the key must not exist yet". Answers false, and changes nothing, when
   * the version is different.
   */
  put(key: string, value: JsonObject, expectedVersion: number): Promise<boolean>;

  /** Removes an item if its version is still `expectedVersion`. Answers false when it is not, or the key is gone. */
  delete(key: string, expectedVersion: number): Promise<boolean>;

  /** Every item whose key starts with the prefix, in any order. */
  list(prefix: string): Promise<StoredItem[]>;

  /**
   * Adds an entry to a chain at position `seq`. Answers false, and changes
   * nothing, unless `seq` is exactly one more than the chain's last position
   * (1 for a chain with no entries).
   */
  append(chain: string, seq: number, entry: JsonObject): Promise<boolean>;

  /** The last entry of a chain, or `undefined` for a chain with no entries. */
  head(chain: string): Promise<JsonObject | undefined>;

  /** Up to `limit` entries of a chain in order, starting at position `fromSeq`. */
  read(chain: string, fromSeq: number, limit: number): Promise<JsonObject[]>;

  /** The names of all chains that have entries. */
  chains(): Promise<string[]>;

  /** Releases what the store holds open. Optional. */
  close?(): void | Promise<void>;
}
