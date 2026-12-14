import { DatabaseSync, type StatementSync } from 'node:sqlite';

import { canonicalize } from '../canonical.js';
import type { Store, StoredItem } from '../store.js';
import type { Json, JsonObject } from '../types.js';

/**
 * The tables. The Python library creates the same ones, so a Node process and
 * a Python process can share one database file.
 */
export const SQLITE_SCHEMA = `
CREATE TABLE IF NOT EXISTS leash_items (
  key     TEXT PRIMARY KEY,
  value   TEXT NOT NULL,
  version INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS leash_record (
  chain TEXT NOT NULL,
  seq   INTEGER NOT NULL,
  entry TEXT NOT NULL,
  PRIMARY KEY (chain, seq)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS leash_meta (
  name  TEXT PRIMARY KEY,
  value INTEGER NOT NULL
) WITHOUT ROWID;
INSERT OR IGNORE INTO leash_meta (name, value) VALUES ('schema', 1);
INSERT OR IGNORE INTO leash_meta (name, value) VALUES ('version', 0);
`;

export interface SqliteStoreOptions {
  /** How long a write waits for another process that is writing, in milliseconds. Default 5000. */
  busyTimeoutMs?: number;
}

/**
 * A store in one SQLite file, using the SQLite that ships with Node (22.13 or
 * newer). Several processes on one machine can use the same file at once.
 *
 * Pass a file path, or `:memory:` for a database that lives only as long as
 * the store.
 */
export class SqliteStore implements Store {
  readonly #db: DatabaseSync;
  readonly #statements = new Map<string, StatementSync>();

  constructor(path: string, options: SqliteStoreOptions = {}) {
    this.#db = new DatabaseSync(path);
    const timeout = Math.max(0, Math.trunc(options.busyTimeoutMs ?? 5000));
    this.#db.exec(`PRAGMA busy_timeout = ${timeout}`);
    if (path !== ':memory:') this.#db.exec('PRAGMA journal_mode = WAL');
    this.#db.exec(SQLITE_SCHEMA);
  }

  #sql(text: string): StatementSync {
    let statement = this.#statements.get(text);
    if (statement === undefined) {
      statement = this.#db.prepare(text);
      this.#statements.set(text, statement);
    }
    return statement;
  }

  /** Runs the work as one write that no other process can interleave with. */
  #write<T>(work: () => T): T {
    this.#db.exec('BEGIN IMMEDIATE');
    try {
      const result = work();
      this.#db.exec('COMMIT');
      return result;
    } catch (error) {
      try {
        this.#db.exec('ROLLBACK');
      } catch {
        // The transaction is already gone. The first error is the one to report.
      }
      throw error;
    }
  }

  #item(row: Record<string, unknown>): StoredItem {
    return { key: row.key as string, value: JSON.parse(row.value as string) as JsonObject, version: Number(row.version) };
  }

  async get(key: string): Promise<StoredItem | undefined> {
    const row = this.#sql('SELECT key, value, version FROM leash_items WHERE key = ?').get(key);
    return row === undefined ? undefined : this.#item(row);
  }

  async put(key: string, value: JsonObject, expectedVersion: number): Promise<boolean> {
    const text = canonicalize(value as Json);
    return this.#write(() => {
      const row = this.#sql('SELECT version FROM leash_items WHERE key = ?').get(key);
      if (Number(row?.version ?? 0) !== expectedVersion) return false;
      this.#sql("UPDATE leash_meta SET value = value + 1 WHERE name = 'version'").run();
      const next = this.#sql("SELECT value FROM leash_meta WHERE name = 'version'").get();
      this.#sql('INSERT OR REPLACE INTO leash_items (key, value, version) VALUES (?, ?, ?)').run(key, text, Number(next?.value));
      return true;
    });
  }

  async delete(key: string, expectedVersion: number): Promise<boolean> {
    return this.#write(() => {
      const result = this.#sql('DELETE FROM leash_items WHERE key = ? AND version = ?').run(key, expectedVersion);
      return Number(result.changes) === 1;
    });
  }

  async list(prefix: string): Promise<StoredItem[]> {
    if (prefix === '') {
      return this.#sql('SELECT key, value, version FROM leash_items').all().map((row) => this.#item(row));
    }
    const last = prefix.charCodeAt(prefix.length - 1);
    if (last < 0x7f) {
      // Keys are compared byte by byte, so the keys with this prefix are exactly those from the
      // prefix up to, and not including, the prefix with its last character raised by one.
      const end = prefix.slice(0, -1) + String.fromCharCode(last + 1);
      const rows = this.#sql('SELECT key, value, version FROM leash_items WHERE key >= ? AND key < ?').all(prefix, end);
      return rows.map((row) => this.#item(row));
    }
    // Any other prefix: compare the start of every key. substr counts characters and the comparison is exact.
    const rows = this.#sql('SELECT key, value, version FROM leash_items WHERE substr(key, 1, length(?)) = ?').all(
      prefix,
      prefix,
    );
    return rows.map((row) => this.#item(row));
  }

  async append(chain: string, seq: number, entry: JsonObject): Promise<boolean> {
    const text = canonicalize(entry as Json);
    return this.#write(() => {
      const row = this.#sql('SELECT MAX(seq) AS last FROM leash_record WHERE chain = ?').get(chain);
      if (Number(row?.last ?? 0) !== seq - 1) return false;
      this.#sql('INSERT INTO leash_record (chain, seq, entry) VALUES (?, ?, ?)').run(chain, seq, text);
      return true;
    });
  }

  async head(chain: string): Promise<JsonObject | undefined> {
    const row = this.#sql('SELECT entry FROM leash_record WHERE chain = ? ORDER BY seq DESC LIMIT 1').get(chain);
    return row === undefined ? undefined : (JSON.parse(row.entry as string) as JsonObject);
  }

  async read(chain: string, fromSeq: number, limit: number): Promise<JsonObject[]> {
    const rows = this.#sql('SELECT entry FROM leash_record WHERE chain = ? AND seq >= ? ORDER BY seq LIMIT ?').all(
      chain,
      Math.max(1, Math.trunc(fromSeq)),
      Math.max(0, Math.trunc(limit)),
    );
    return rows.map((row) => JSON.parse(row.entry as string) as JsonObject);
  }

  async chains(): Promise<string[]> {
    const rows = this.#sql('SELECT DISTINCT chain FROM leash_record ORDER BY chain').all();
    return rows.map((row) => row.chain as string);
  }

  close(): void {
    this.#statements.clear();
    this.#db.close();
  }
}
