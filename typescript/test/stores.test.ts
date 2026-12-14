import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, describe, it } from 'node:test';

import { MemoryStore } from '../src/stores/memory.js';
import { SqliteStore } from '../src/stores/sqlite.js';
import type { Store } from '../src/store.js';
import { checkStore } from '../src/testing.js';
import type { JsonObject } from '../src/types.js';

const folder = mkdtempSync(join(tmpdir(), 'leash-kit-'));
after(() => rmSync(folder, { recursive: true, force: true }));
let files = 0;
const newFile = () => join(folder, `store-${++files}.db`);

describe('MemoryStore', () => {
  it('keeps every rule a store must keep', async () => {
    await checkStore(() => new MemoryStore());
  });
});

describe('SqliteStore', () => {
  it('keeps every rule a store must keep, in memory', async () => {
    await checkStore(() => new SqliteStore(':memory:'));
  });

  it('keeps every rule a store must keep, in a file', async () => {
    await checkStore(() => new SqliteStore(newFile()));
  });

  it('keeps what it holds after it is closed and opened again', async () => {
    const file = newFile();
    const first = new SqliteStore(file);
    assert.equal(await first.put('grant/a', { n: 1 }, 0), true);
    assert.equal(await first.append('acme', 1, { seq: 1 }), true);
    const version = (await first.get('grant/a'))?.version;
    first.close();

    const second = new SqliteStore(file);
    assert.deepEqual(await second.get('grant/a'), { key: 'grant/a', value: { n: 1 }, version });
    assert.deepEqual(await second.head('acme'), { seq: 1 });
    assert.equal(await second.put('grant/b', { n: 2 }, 0), true);
    assert.notEqual((await second.get('grant/b'))?.version, version, 'versions keep counting up across restarts');
    second.close();
  });

  it('lets two connections to one file write without stepping on each other', async () => {
    const file = newFile();
    const one = new SqliteStore(file);
    const two = new SqliteStore(file);
    assert.equal(await one.put('k', { from: 'one' }, 0), true);
    assert.equal(await two.put('k', { from: 'two' }, 0), false, 'the second connection sees the first one\'s write');
    const item = await two.get('k');
    assert.deepEqual(item?.value, { from: 'one' });
    assert.equal(await two.put('k', { from: 'two' }, item!.version), true);
    assert.equal(await one.put('k', { from: 'one again' }, item!.version), false);

    assert.equal(await one.append('c', 1, { seq: 1 }), true);
    assert.equal(await two.append('c', 1, { seq: 1, other: true }), false);
    assert.equal(await two.append('c', 2, { seq: 2 }), true);
    assert.deepEqual(await one.read('c', 1, 10), [{ seq: 1 }, { seq: 2 }]);
    one.close();
    two.close();
  });
});

describe('checkStore', () => {
  // A checker that cannot fail proves nothing. Each of these stores breaks one rule on purpose.
  const broken: Array<[string, (store: MemoryStore) => Store, RegExp]> = [
    [
      'a store that ignores the expected version',
      (store) => Object.assign(store, { put: async (key: string, value: JsonObject) => MemoryStore.prototype.put.call(store, key, value, (await store.get(key))?.version ?? 0) }),
      /put must refuse/,
    ],
    [
      'a store that reuses versions after a delete',
      (store) => {
        const counts = new Map<string, number>();
        const values = new Map<string, JsonObject>();
        return Object.assign(store, {
          get: async (key: string) => (values.has(key) ? { key, value: structuredClone(values.get(key)!), version: counts.get(key)! } : undefined),
          put: async (key: string, value: JsonObject, expected: number) => {
            if ((values.has(key) ? counts.get(key)! : 0) !== expected) return false;
            counts.set(key, values.has(key) ? counts.get(key)! + 1 : 1);
            values.set(key, structuredClone(value));
            return true;
          },
          delete: async (key: string, expected: number) => {
            if (!values.has(key) || counts.get(key) !== expected) return false;
            values.delete(key);
            return true;
          },
        });
      },
      /never get the same version twice/,
    ],
    [
      'a store that hands out the objects it holds',
      (store) => {
        const held = new Map<string, { value: JsonObject; version: number }>();
        let version = 0;
        return Object.assign(store, {
          get: async (key: string) => (held.has(key) ? { key, ...held.get(key)! } : undefined),
          put: async (key: string, value: JsonObject, expected: number) => {
            if ((held.get(key)?.version ?? 0) !== expected) return false;
            held.set(key, { value, version: ++version });
            return true;
          },
          delete: async (key: string, expected: number) => held.get(key)?.version === expected && held.delete(key),
        });
      },
      /must not change what is stored/,
    ],
    [
      'a store whose list matches loosely',
      (store) => Object.assign(store, { list: async (prefix: string) => (await MemoryStore.prototype.list.call(store, '')).filter((item) => item.key.toLowerCase().startsWith(prefix.toLowerCase())) }),
      /list must/,
    ],
    [
      'a store that accepts an entry at any position',
      (store) => {
        const chains = new Map<string, JsonObject[]>();
        return Object.assign(store, {
          append: async (chain: string, _seq: number, entry: JsonObject) => {
            chains.set(chain, [...(chains.get(chain) ?? []), structuredClone(entry)]);
            return true;
          },
          head: async (chain: string) => chains.get(chain)?.at(-1),
          read: async (chain: string, from: number, limit: number) => (chains.get(chain) ?? []).slice(from - 1, from - 1 + limit),
        });
      },
      /append must refuse/,
    ],
    [
      'a store that lets several writers win the same version',
      (store) =>
        Object.assign(store, {
          put: async (key: string, value: JsonObject, expected: number) => {
            const current = (await store.get(key))?.version ?? 0;
            await new Promise((resolve) => setTimeout(resolve, 1));
            if (current !== expected) return false;
            return MemoryStore.prototype.put.call(store, key, value, (await store.get(key))?.version ?? 0);
          },
        }),
      /exactly one must win/,
    ],
  ];

  for (const [name, breakIt, message] of broken) {
    it(`catches ${name}`, async () => {
      await assert.rejects(checkStore(() => breakIt(new MemoryStore())), (error: unknown) => {
        assert.ok(error instanceof assert.AssertionError, `an AssertionError is expected, got ${String(error)}`);
        assert.match(error.message, message);
        return true;
      });
    });
  }
});
