import type { RecordLog } from './record.js';
import type { Store } from './store.js';
import type { Approval } from './types.js';

/** What the parts of the kit share. Internal. */
export interface Context {
  store: Store;
  log: RecordLog;
  /** The current time, as text. */
  now: () => string;
  /** Makes a new id that starts with the prefix. */
  newId: (prefix: string) => string;
  onError: (error: unknown, context: string) => void;
  /** The actions the product has defined, or `undefined` when it has defined none. */
  knownActions: () => ReadonlySet<string> | undefined;
  approvalTtlSeconds: number;
  approvalPollMs: number;
  notify: ((approval: Approval) => void | Promise<void>) | undefined;
}

/** How often an operation is tried again when the store changed under it. */
export const RETRIES = 20;

/** Removes an item whatever its version. Used for clearing up; failure is not an error. */
export async function discard(store: Store, key: string): Promise<void> {
  for (let attempt = 0; attempt < 3; attempt++) {
    const item = await store.get(key);
    if (item === undefined) return;
    if (await store.delete(key, item.version)) return;
  }
}
