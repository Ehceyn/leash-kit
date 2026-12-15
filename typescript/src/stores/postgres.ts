import { canonicalize } from '../canonical.js';
import type { Store, StoredItem } from '../store.js';
import type { Json, JsonObject } from '../types.js';

/**
 * The tables. The Python library creates the same ones, so a Node process and
 * a Python process can share one database.
 *
 * Keys and chain names are compared byte by byte (`COLLATE "C"`), whatever the
 * database's own collation is: capital and small letters are told apart, and
 * a search by prefix can use the index.
 */
export const POSTGRES_SCHEMA = `
CREATE SEQUENCE IF NOT EXISTS leash_version;
CREATE TABLE IF NOT EXISTS leash_items (
  key     text COLLATE "C" PRIMARY KEY,
  value   text NOT NULL,
  version bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS leash_record (
  chain text COLLATE "C" NOT NULL,
  seq   bigint NOT NULL CHECK (seq >= 1),
  entry text NOT NULL,
  PRIMARY KEY (chain, seq)
);
CREATE TABLE IF NOT EXISTS leash_meta (
  name  text PRIMARY KEY,
  value bigint NOT NULL
);
INSERT INTO leash_meta (name, value) VALUES ('schema', 1) ON CONFLICT (name) DO NOTHING;
`;

/**
 * What the store needs from a PostgreSQL client: the `query` method of a
 * `Pool` from the `pg` package. Anything with the same method will do.
 */
export interface PostgresClient {
  query(text: string, values?: unknown[]): Promise<{ rows: Array<Record<string, unknown>>; rowCount?: number | null }>;
}

// Two servers that start together must not both create the tables. The number is "leashkit" read as a 64-bit integer.
const SETUP = `SELECT pg_advisory_xact_lock(7810756277044996468);${POSTGRES_SCHEMA}`;
const LAYOUT = `SELECT value FROM leash_meta WHERE name = 'schema'`;

const GET = 'SELECT key, value, version FROM leash_items WHERE key = $1';
const CREATE = `INSERT INTO leash_items (key, value, version) VALUES ($1, $2, nextval('leash_version')) ON CONFLICT (key) DO NOTHING`;
const REPLACE = `UPDATE leash_items SET value = $2, version = nextval('leash_version') WHERE key = $1 AND version = $3`;
const DELETE = 'DELETE FROM leash_items WHERE key = $1 AND version = $2';
const LIST_ALL = 'SELECT key, value, version FROM leash_items';
const LIST_RANGE = 'SELECT key, value, version FROM leash_items WHERE key >= $1 AND key < $2';
const LIST_START = 'SELECT key, value, version FROM leash_items WHERE starts_with(key, $1)';
// One statement: the position is taken only if it is the next one, and the primary key settles a tie.
const APPEND = `INSERT INTO leash_record (chain, seq, entry)
SELECT $1::text, $2::bigint, $3::text
WHERE $2::bigint = 1 + COALESCE((SELECT MAX(seq) FROM leash_record WHERE chain = $1::text), 0)
ON CONFLICT (chain, seq) DO NOTHING`;
const HEAD = 'SELECT entry FROM leash_record WHERE chain = $1 ORDER BY seq DESC LIMIT 1';
const READ = 'SELECT entry FROM leash_record WHERE chain = $1 AND seq >= $2 ORDER BY seq LIMIT $3';
// Steps from one chain name to the next through the index, so that it does not read every entry of the record.
const CHAINS = `WITH RECURSIVE names AS (
  (SELECT chain FROM leash_record ORDER BY chain LIMIT 1)
  UNION ALL
  SELECT (SELECT r.chain FROM leash_record r WHERE r.chain > names.chain ORDER BY r.chain LIMIT 1)
  FROM names WHERE names.chain IS NOT NULL
)
SELECT chain FROM names WHERE chain IS NOT NULL ORDER BY chain`;

/** A whole number from 0 up that a JSON number holds exactly. Anything else can be no version and no position. */
function isCount(value: number): boolean {
  return Number.isSafeInteger(value) && value >= 0;
}

/**
 * PostgreSQL reports this when a transaction lost against another one that
 * changed the same row first. It happens when the connection runs at the
 * isolation level "repeatable read" or "serializable". Nothing was written.
 */
function lostToAnotherWriter(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { code?: unknown }).code === '40001';
}

/**
 * A store in a PostgreSQL database, for products that run on more than one
 * server. Any number of servers, in either language, can share the database.
 *
 * Pass a `Pool` from the `pg` package. The pool stays yours: the store does
 * not close it.
 *
 * ```ts
 * import pg from 'pg';
 * import { PostgresStore } from 'leash-kit/postgres';
 *
 * const store = new PostgresStore(new pg.Pool({ connectionString: process.env.DATABASE_URL }));
 * await store.setup();
 * ```
 *
 * Connect to the primary, not to a replica: a write must be visible to the
 * next read, on whatever server it arrives.
 */
export class PostgresStore implements Store {
  readonly #db: PostgresClient;

  constructor(client: PostgresClient) {
    this.#db = client;
  }

  /**
   * Creates the tables if they are not there yet. Safe to run on every start,
   * and from several servers at once. A product that creates its tables in
   * migrations can apply `POSTGRES_SCHEMA` there and never call this.
   *
   * Throws when the database cannot hold the kit's data as it is: when its
   * encoding is not UTF8, or when the tables were made by a later version of
   * the kit with another layout.
   */
  async setup(): Promise<void> {
    const { rows } = await this.#db.query('SHOW server_encoding');
    const encoding = String(rows[0]?.server_encoding);
    if (encoding !== 'UTF8') {
      throw new Error(`leash-kit needs a database with the encoding UTF8, and this one has ${encoding}`);
    }
    await this.#db.query(SETUP);
    const layout = String((await this.#db.query(LAYOUT)).rows[0]?.value);
    if (layout !== '1') {
      throw new Error(`the leash-kit tables in this database have the layout ${layout}, and this version of leash-kit knows only the layout 1`);
    }
  }

  /** Runs a write that either changes one row or none, and says which. */
  async #write(text: string, values: unknown[]): Promise<boolean> {
    try {
      const result = await this.#db.query(text, values);
      return result.rowCount === 1;
    } catch (error) {
      if (lostToAnotherWriter(error)) return false;
      throw error;
    }
  }

  #item(row: Record<string, unknown>): StoredItem {
    // The driver hands a 64-bit number back as text.
    return { key: row.key as string, value: JSON.parse(row.value as string) as JsonObject, version: Number(row.version) };
  }

  async get(key: string): Promise<StoredItem | undefined> {
    const { rows } = await this.#db.query(GET, [key]);
    return rows[0] === undefined ? undefined : this.#item(rows[0]);
  }

  async put(key: string, value: JsonObject, expectedVersion: number): Promise<boolean> {
    const text = canonicalize(value as Json);
    if (!isCount(expectedVersion)) return false;
    return expectedVersion === 0 ? this.#write(CREATE, [key, text]) : this.#write(REPLACE, [key, text, expectedVersion]);
  }

  async delete(key: string, expectedVersion: number): Promise<boolean> {
    if (!isCount(expectedVersion) || expectedVersion === 0) return false;
    return this.#write(DELETE, [key, expectedVersion]);
  }

  async list(prefix: string): Promise<StoredItem[]> {
    let rows: Array<Record<string, unknown>>;
    if (prefix === '') {
      ({ rows } = await this.#db.query(LIST_ALL));
    } else {
      const last = prefix.charCodeAt(prefix.length - 1);
      if (last < 0x7f) {
        // Keys are compared byte by byte, so the keys with this prefix are exactly those from the
        // prefix up to, and not including, the prefix with its last character raised by one.
        const end = prefix.slice(0, -1) + String.fromCharCode(last + 1);
        ({ rows } = await this.#db.query(LIST_RANGE, [prefix, end]));
      } else {
        // Any other prefix: compare the start of every key.
        ({ rows } = await this.#db.query(LIST_START, [prefix]));
      }
    }
    return rows.map((row) => this.#item(row));
  }

  async append(chain: string, seq: number, entry: JsonObject): Promise<boolean> {
    const text = canonicalize(entry as Json);
    if (!isCount(seq) || seq === 0) return false;
    return this.#write(APPEND, [chain, seq, text]);
  }

  async head(chain: string): Promise<JsonObject | undefined> {
    const { rows } = await this.#db.query(HEAD, [chain]);
    return rows[0] === undefined ? undefined : (JSON.parse(rows[0].entry as string) as JsonObject);
  }

  async read(chain: string, fromSeq: number, limit: number): Promise<JsonObject[]> {
    const from = Math.max(1, Math.trunc(fromSeq));
    const count = Math.min(Number.MAX_SAFE_INTEGER, Math.max(0, Math.trunc(limit)));
    // A position or a limit that is no number, or a position beyond any entry: there is nothing to read.
    if (!(from <= Number.MAX_SAFE_INTEGER) || !(count > 0)) return [];
    const { rows } = await this.#db.query(READ, [chain, from, count]);
    return rows.map((row) => JSON.parse(row.entry as string) as JsonObject);
  }

  async chains(): Promise<string[]> {
    const { rows } = await this.#db.query(CHAINS);
    return rows.map((row) => row.chain as string);
  }
}
