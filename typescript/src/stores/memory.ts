import { canonicalize } from '../canonical.js';
import type { Store, StoredItem } from '../store.js';
import type { Json, JsonObject } from '../types.js';

/**
 * A store that lives in memory and is gone when the process ends. For tests,
 * demos and trying the kit out. Use `SqliteStore`, or a store on your own
 * database, for anything that must last.
 */
export class MemoryStore implements Store {
  // Values are kept as text, so that nothing the caller holds can change what is stored.
  readonly #items = new Map<string, { text: string; version: number }>();
  readonly #chains = new Map<string, string[]>();
  #version = 0;

  async get(key: string): Promise<StoredItem | undefined> {
    const item = this.#items.get(key);
    return item === undefined ? undefined : { key, value: JSON.parse(item.text) as JsonObject, version: item.version };
  }

  async put(key: string, value: JsonObject, expectedVersion: number): Promise<boolean> {
    const text = canonicalize(value as Json);
    if ((this.#items.get(key)?.version ?? 0) !== expectedVersion) return false;
    this.#items.set(key, { text, version: ++this.#version });
    return true;
  }

  async delete(key: string, expectedVersion: number): Promise<boolean> {
    const item = this.#items.get(key);
    if (item === undefined || item.version !== expectedVersion) return false;
    this.#items.delete(key);
    return true;
  }

  async list(prefix: string): Promise<StoredItem[]> {
    const result: StoredItem[] = [];
    for (const [key, item] of this.#items) {
      if (key.startsWith(prefix)) result.push({ key, value: JSON.parse(item.text) as JsonObject, version: item.version });
    }
    return result;
  }

  async append(chain: string, seq: number, entry: JsonObject): Promise<boolean> {
    const text = canonicalize(entry as Json);
    const entries = this.#chains.get(chain) ?? [];
    if (seq !== entries.length + 1) return false;
    entries.push(text);
    this.#chains.set(chain, entries);
    return true;
  }

  async head(chain: string): Promise<JsonObject | undefined> {
    const entries = this.#chains.get(chain);
    return entries === undefined || entries.length === 0 ? undefined : (JSON.parse(entries[entries.length - 1] as string) as JsonObject);
  }

  async read(chain: string, fromSeq: number, limit: number): Promise<JsonObject[]> {
    const entries = this.#chains.get(chain) ?? [];
    const start = Math.max(1, Math.trunc(fromSeq)) - 1;
    return entries.slice(start, start + Math.max(0, Math.trunc(limit))).map((text) => JSON.parse(text) as JsonObject);
  }

  async chains(): Promise<string[]> {
    return [...this.#chains.keys()].sort();
  }
}
