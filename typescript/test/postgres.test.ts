/**
 * The store on PostgreSQL, against a real server.
 *
 * These tests need a database to work in. Give its address in the environment
 * variable LEASH_KIT_POSTGRES_URL, for example
 * postgres://postgres@127.0.0.1:5432/postgres. The role must be allowed to
 * create schemas and roles: every test works in a schema of its own, which is
 * dropped afterwards. Without the variable the tests are skipped, unless
 * LEASH_KIT_REQUIRE_POSTGRES is set: then its absence is an error.
 */
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { after, describe, it } from 'node:test';

import pg from 'pg';

import { canonicalize } from '../src/canonical.js';
import { POSTGRES_SCHEMA, PostgresStore, type PostgresClient } from '../src/stores/postgres.js';
import type { Store } from '../src/store.js';
import { checkStore } from '../src/testing.js';
import type { Json } from '../src/types.js';
import { WHO, bookkeeper, setup } from './helpers.js';
import { VECTORS_DIR } from './make-vectors.js';
import { runScenario, type Scenario } from './scenario.js';

const URL = process.env.LEASH_KIT_POSTGRES_URL;
if (URL === undefined && process.env.LEASH_KIT_REQUIRE_POSTGRES) {
  // Where these tests must run (the project's own CI), a silent skip would hide that they did not.
  throw new Error('LEASH_KIT_REQUIRE_POSTGRES is set, and LEASH_KIT_POSTGRES_URL is not');
}

/** What docs/stores.md tells a product to grant to the role its servers connect with. */
const GRANTS = `GRANT USAGE ON SCHEMA public TO leash_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON leash_items TO leash_app;
GRANT SELECT, INSERT ON leash_record TO leash_app;
GRANT USAGE ON SEQUENCE leash_version TO leash_app;
`;

const pools: pg.Pool[] = [];
const schemas: string[] = [];
const roles: string[] = [];
let adminPool: pg.Pool | undefined;

function admin(): pg.Pool {
  adminPool ??= new pg.Pool({ connectionString: URL, max: 4 });
  return adminPool;
}

async function newSchema(): Promise<string> {
  const name = `leash_test_${randomBytes(6).toString('hex')}`;
  await admin().query(`CREATE SCHEMA ${name}`);
  schemas.push(name);
  return name;
}

/** A pool whose connections see only the given schema. `settings` are further "-c name=value" settings. */
function poolFor(schema: string, settings = '', extra: pg.PoolConfig = {}): pg.Pool {
  const pool = new pg.Pool({ connectionString: URL, max: 10, options: `-c search_path=${schema} ${settings}`.trim(), ...extra });
  pools.push(pool);
  return pool;
}

/** A store on a schema of its own, with the tables made. Closing it ends its pool. */
async function fresh(settings = ''): Promise<Store & { pool: pg.Pool; schema: string }> {
  const schema = await newSchema();
  const pool = poolFor(schema, settings);
  const store = new PostgresStore(pool);
  await store.setup();
  return Object.assign(store, { pool, schema, close: () => end(pool) });
}

const ended = new Set<pg.Pool>();
async function end(pool: pg.Pool): Promise<void> {
  if (ended.has(pool)) return;
  ended.add(pool);
  await pool.end();
}

after(async () => {
  for (const pool of pools) await end(pool);
  if (adminPool === undefined) return;
  for (const schema of schemas) await adminPool.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE`);
  for (const role of roles) await adminPool.query(`DROP ROLE IF EXISTS ${role}`);
  await adminPool.end();
});

describe('PostgresStore', { skip: URL === undefined ? 'set LEASH_KIT_POSTGRES_URL to run these' : false }, () => {
  it('keeps every rule a store must keep', async () => {
    await checkStore(() => fresh());
  });

  it('keeps every rule when the connections run at the isolation level "repeatable read"', async () => {
    await checkStore(() => fresh('-c default_transaction_isolation=repeatable\\ read'));
  });

  it('keeps every rule when the connections run at the isolation level "serializable"', async () => {
    await checkStore(() => fresh('-c default_transaction_isolation=serializable'));
  });

  it('takes a Pool from the pg package as it is', async () => {
    const schema = await newSchema();
    const pool: pg.Pool = poolFor(schema);
    // This line is the check: a Pool must be accepted without a cast.
    const client: PostgresClient = pool;
    const store = new PostgresStore(client);
    await store.setup();
    assert.equal(await store.put('k', { n: 1 }, 0), true);
    assert.equal(typeof (await store.get('k'))?.version, 'number', 'a version is a number, though the driver hands a 64-bit number back as text');
  });

  it('makes the tables that POSTGRES_SCHEMA names, and compares keys byte by byte', async () => {
    const store = await fresh();
    const tables = await admin().query(
      `SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
       WHERE n.nspname = $1 AND c.relkind IN ('r', 'S') ORDER BY c.relname`,
      [store.schema],
    );
    assert.deepEqual(tables.rows, [
      { relname: 'leash_items', relkind: 'r' },
      { relname: 'leash_meta', relkind: 'r' },
      { relname: 'leash_record', relkind: 'r' },
      { relname: 'leash_version', relkind: 'S' },
    ]);
    const columns = await admin().query(
      `SELECT table_name, column_name, data_type, collation_name FROM information_schema.columns
       WHERE table_schema = $1 ORDER BY table_name, ordinal_position`,
      [store.schema],
    );
    assert.deepEqual(
      columns.rows.map((row) => `${row.table_name}.${row.column_name} ${row.data_type}${row.collation_name === null ? '' : ` ${row.collation_name}`}`),
      [
        'leash_items.key text C',
        'leash_items.value text',
        'leash_items.version bigint',
        'leash_meta.name text',
        'leash_meta.value bigint',
        'leash_record.chain text C',
        'leash_record.seq bigint',
        'leash_record.entry text',
      ],
    );
    assert.deepEqual((await store.pool.query('SELECT name, value FROM leash_meta')).rows, [{ name: 'schema', value: '1' }]);
    assert.ok(POSTGRES_SCHEMA.includes('CREATE TABLE IF NOT EXISTS leash_items'));
  });

  it('can be set up again and again, and by many servers at once', async () => {
    const schema = await newSchema();
    const stores = Array.from({ length: 12 }, () => new PostgresStore(poolFor(schema, '', { max: 2 })));
    await Promise.all(stores.map((store) => store.setup()));
    assert.equal(await stores[0]!.put('k', { n: 1 }, 0), true);
    await Promise.all(stores.map((store) => store.setup()));
    assert.deepEqual((await stores[11]!.get('k'))?.value, { n: 1 }, 'setting up again must leave what is stored alone');
    assert.deepEqual((await admin().query(`SELECT name, value FROM ${schema}.leash_meta`)).rows, [{ name: 'schema', value: '1' }]);
  });

  it('refuses tables with a layout it does not know', async () => {
    const store = await fresh();
    assert.equal(await store.put('k', { n: 1 }, 0), true);
    await store.pool.query(`UPDATE leash_meta SET value = 2 WHERE name = 'schema'`);
    await assert.rejects(new PostgresStore(store.pool).setup(), /have the layout 2, and this version of leash-kit knows only the layout 1/);
    await store.pool.query(`UPDATE leash_meta SET value = 1 WHERE name = 'schema'`);
    await new PostgresStore(store.pool).setup();
    assert.deepEqual((await store.get('k'))?.value, { n: 1 });
  });

  it('works when the tables were made from POSTGRES_SCHEMA, without setup', async () => {
    const schema = await newSchema();
    const pool = poolFor(schema);
    await pool.query(POSTGRES_SCHEMA);
    const store = new PostgresStore(pool);
    assert.equal(await store.put('k', { n: 1 }, 0), true);
    assert.equal(await store.append('', 1, { seq: 1 }), true);
    assert.deepEqual(await store.chains(), ['']);
  });

  it('lets an error from the database through when the tables are not there', async () => {
    const store = new PostgresStore(poolFor(await newSchema()));
    await assert.rejects(store.get('k'), /leash_items/);
    await assert.rejects(store.put('k', { n: 1 }, 0), /leash_items/);
    await assert.rejects(store.append('c', 1, { seq: 1 }), /leash_record/);
  });

  it('keeps what it holds for the next pool, and counts versions on', async () => {
    const first = await fresh();
    assert.equal(await first.put('grant/a', { n: 1 }, 0), true);
    assert.equal(await first.append('acme', 1, { seq: 1 }), true);
    const version = (await first.get('grant/a'))?.version;
    await first.close?.();

    const second = new PostgresStore(poolFor(first.schema));
    assert.deepEqual(await second.get('grant/a'), { key: 'grant/a', value: { n: 1 }, version });
    assert.deepEqual(await second.head('acme'), { seq: 1 });
    assert.equal(await second.put('grant/b', { n: 2 }, 0), true);
    assert.ok((await second.get('grant/b'))!.version > version!, 'versions keep counting up');
  });

  it('lets two pools on one database write without stepping on each other', async () => {
    const one = await fresh();
    const two = new PostgresStore(poolFor(one.schema));
    assert.equal(await one.put('k', { from: 'one' }, 0), true);
    assert.equal(await two.put('k', { from: 'two' }, 0), false, 'the second pool sees the first one\'s write');
    const item = await two.get('k');
    assert.deepEqual(item?.value, { from: 'one' });
    assert.equal(await two.put('k', { from: 'two' }, item!.version), true);
    assert.equal(await one.put('k', { from: 'one again' }, item!.version), false);

    assert.equal(await one.append('c', 1, { seq: 1 }), true);
    assert.equal(await two.append('c', 1, { seq: 1, other: true }), false);
    assert.equal(await two.append('c', 2, { seq: 2 }), true);
    assert.deepEqual(await one.read('c', 1, 10), [{ seq: 1 }, { seq: 2 }]);
  });

  it('answers false, and asks the database nothing, for a version or a position that cannot be one', async () => {
    const store = await fresh();
    assert.equal(await store.put('k', { n: 1 }, 0), true);
    const version = (await store.get('k'))!.version;
    for (const odd of [-1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, 2 ** 53]) {
      assert.equal(await store.put('k', { n: 2 }, odd), false, `put with expected version ${odd}`);
      assert.equal(await store.delete('k', odd), false, `delete with expected version ${odd}`);
      assert.equal(await store.append('c', odd, { n: 1 }), false, `append at position ${odd}`);
    }
    assert.equal(await store.delete('k', 0), false);
    assert.deepEqual((await store.get('k'))?.value, { n: 1 });
    assert.equal((await store.get('k'))?.version, version);
    assert.equal(await store.head('c'), undefined);

    assert.equal(await store.append('c', 1, { seq: 1 }), true);
    assert.equal(await store.append('c', 2, { seq: 2 }), true);
    assert.deepEqual(await store.read('c', -5, 10), [{ seq: 1 }, { seq: 2 }], 'a position below 1 reads from the start');
    assert.deepEqual(await store.read('c', 1.9, 1.9), [{ seq: 1 }]);
    assert.deepEqual(await store.read('c', 1, Number.POSITIVE_INFINITY), [{ seq: 1 }, { seq: 2 }]);
    assert.deepEqual(await store.read('c', Number.POSITIVE_INFINITY, 10), []);
    assert.deepEqual(await store.read('c', Number.NaN, 10), []);
    assert.deepEqual(await store.read('c', 1, Number.NaN), []);
    assert.deepEqual(await store.read('c', 1, -3), []);
  });

  it('leaves nothing half done when a value cannot be written as JSON', async () => {
    const store = await fresh();
    assert.equal(await store.put('k', { n: 1 }, 0), true);
    const version = (await store.get('k'))!.version;
    await assert.rejects(store.put('k', { n: 10n } as never, version), TypeError);
    await assert.rejects(store.append('c', 1, { run: () => 1 } as never), TypeError);
    assert.deepEqual(await store.get('k'), { key: 'k', value: { n: 1 }, version });
    assert.equal(await store.head('c'), undefined);
  });

  it('names the chains in the order of their bytes, however many entries they hold', async () => {
    const store = await fresh();
    // By code point, which is the order of the bytes in UTF-8, a character beyond U+FFFF comes after U+FFEE.
    const names = ['😀', '￮', 'b', 'a', '', '퟿', 'B', 'tenant/with/slashes', 'a%', 'a_'];
    for (const name of names) {
      for (let seq = 1; seq <= 3; seq++) assert.equal(await store.append(name, seq, { name, seq }), true);
    }
    assert.deepEqual(await store.chains(), ['', 'B', 'a', 'a%', 'a_', 'b', 'tenant/with/slashes', '퟿', '￮', '😀']);
    const plain = await store.pool.query('SELECT DISTINCT chain FROM leash_record ORDER BY chain');
    assert.deepEqual(await store.chains(), plain.rows.map((row) => row.chain), 'the same names as a plain DISTINCT gives');
  });

  it('finds a prefix through the index', async () => {
    const store = await fresh();
    for (let n = 0; n < 300; n++) assert.equal(await store.put(`grant/t${n % 7}/agent-${n}/user`, { n }, 0), true);
    assert.equal((await store.list('grant/t3/')).length, 43);
    assert.equal((await store.list('grant/')).length, 300);
    // A table this small is read whole, index or not. With that way closed, the plan shows whether the
    // index can serve the question at all: it cannot when the keys are compared by a language's rules.
    const client = await store.pool.connect();
    try {
      await client.query('BEGIN');
      await client.query('SET LOCAL enable_seqscan = off');
      const plan = await client.query(`EXPLAIN SELECT key, value, version FROM leash_items WHERE key >= 'grant/t3/' AND key < 'grant/t30'`);
      const text = plan.rows.map((row) => row['QUERY PLAN']).join('\n');
      assert.match(text, /Index Cond: \(\(key >= 'grant\/t3\/'::text\) AND \(key < 'grant\/t30'::text\)\)/, text);
      await client.query('ROLLBACK');
    } finally {
      client.release();
    }
  });

  it('finds the right keys whatever character a prefix ends in', async () => {
    const store = await fresh();
    const keys = ['a', 'a}', 'a}z', 'a~', 'a~z', 'a\u007f', 'a\u007fz', 'a\u0080', 'a\u0080z', 'a\uffff', 'a\uffffz', 'a\ud83d\ude00', 'b'];
    for (const key of keys) assert.equal(await store.put(key, { key }, 0), true, JSON.stringify(key));
    const under = async (prefix: string) => (await store.list(prefix)).map((item) => item.key).sort();
    for (const prefix of ['a', 'a}', 'a~', 'a\u007f', 'a\u0080', 'a\uffff', 'a\ud83d\ude00', 'b', 'c', '~', '\u007f']) {
      assert.deepEqual(await under(prefix), keys.filter((key) => key.startsWith(prefix)).sort(), `the prefix ${JSON.stringify(prefix)}`);
    }
  });

  it('works for a role that may only read and add to the record', async () => {
    const owner = await fresh();
    const role = `leash_app_${randomBytes(6).toString('hex')}`;
    roles.push(role);
    // A password, for servers that ask every role for one.
    const password = randomBytes(12).toString('hex');
    await admin().query(`CREATE ROLE ${role} LOGIN PASSWORD '${password}'`);
    await owner.pool.query(GRANTS.replaceAll('public', owner.schema).replaceAll('leash_app', role));
    const address = new globalThis.URL(URL!);
    address.username = role;
    address.password = password;
    const pool = new pg.Pool({ connectionString: address.toString(), max: 10, options: `-c search_path=${owner.schema}` });
    pools.push(pool);
    const store = new PostgresStore(pool);

    const kit = setup({ store });
    await kit.leash.grants.create(bookkeeper({ limits: [{ max: 3, per: 'grant' }] }));
    let allowed = 0;
    for (let n = 0; n < 5; n++) {
      const decision = await kit.leash.authorize({ principal: WHO, action: 'invoices.read', input: { n } });
      if (decision.status === 'allowed') {
        allowed++;
        await decision.complete();
      }
    }
    assert.equal(allowed, 3);
    assert.deepEqual(kit.errors, []);
    assert.equal((await kit.leash.record.verify()).ok, true);

    await assert.rejects(pool.query(`UPDATE leash_record SET entry = '{}' WHERE seq = 1`), /permission denied/);
    await assert.rejects(pool.query('DELETE FROM leash_record'), /permission denied/);
    await assert.rejects(pool.query('TRUNCATE leash_record'), /permission denied/);
    // The role cannot make the tables: setting up is for the role that owns them.
    await assert.rejects(new PostgresStore(pool).setup(), /permission denied/);
    assert.equal((await kit.leash.record.verify()).ok, true);
    await end(pool);
    // A role holds privileges until they are taken back, and cannot be dropped before.
    await admin().query(`DROP OWNED BY ${role}`);
  });

  it('runs the grants that the guide shows', () => {
    const guide = readFileSync(join(VECTORS_DIR, '..', '..', 'docs', 'stores.md'), 'utf8').replace(/\r\n/g, '\n');
    assert.ok(guide.includes(GRANTS));
  });

  it('holds a limit when many calls arrive at once through two pools', async () => {
    const first = await fresh();
    // Each kit counts its own ids in tests; real ids are random. Keep the two apart.
    let id = 1_000_000;
    const kits = [
      setup({ store: first }),
      setup({ store: new PostgresStore(poolFor(first.schema)), ids: (prefix) => `${prefix}${++id}` }),
    ];
    const grant = await kits[0]!.leash.grants.create(bookkeeper({ limits: [{ max: 25, per: 'grant' }] }));

    const outcomes = await Promise.all(
      Array.from({ length: 64 }, async (_, n) => {
        const decision = await kits[n % 2]!.leash.authorize({ principal: WHO, action: 'invoices.read', input: { n } });
        if (decision.status !== 'allowed') return false;
        await decision.complete();
        return true;
      }),
    );
    assert.equal(outcomes.filter(Boolean).length, 25);
    assert.equal((await kits[1]!.leash.grants.usage(grant.id))[0]?.used, 25);
    const result = await kits[0]!.leash.record.verify();
    assert.equal(result.ok, true);
    assert.equal(result.checked, 1 + 64 + 25);
    const types = await kits[1]!.types();
    assert.deepEqual(
      [types.filter((type) => type === 'action.allowed').length, types.filter((type) => type === 'action.denied').length, types.filter((type) => type === 'action.completed').length],
      [25, 39, 25],
    );
    for (const kit of kits) assert.deepEqual(kit.errors, []);
  });

  for (const name of ['scenario-bookkeeping.json', 'scenario-signed.json']) {
    it(`gives every answer, record line and stored item of ${name}`, async () => {
      const scenario = JSON.parse(readFileSync(join(VECTORS_DIR, name), 'utf8')) as Scenario & {
        records: Record<string, string[]>;
        store: Record<string, Json>;
      };
      const outcome = await runScenario(scenario, await fresh());
      assert.deepEqual(outcome.problems, []);
      assert.equal(outcome.results.length, scenario.steps.length);
      for (const [index, step] of scenario.steps.entries()) {
        assert.equal(canonicalize(outcome.results[index]!), canonicalize(step.expect as Json), `step ${index + 1}`);
      }
      assert.deepEqual(outcome.records, scenario.records);
      assert.deepEqual(Object.keys(outcome.store).sort(), Object.keys(scenario.store).sort());
      for (const [key, value] of Object.entries(scenario.store)) {
        assert.equal(canonicalize(outcome.store[key]!), canonicalize(value), key);
      }
    });
  }
});
