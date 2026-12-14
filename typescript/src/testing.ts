/**
 * A check for stores. If you write a `Store` on your own database, run this
 * against it: it exercises every rule the kit relies on.
 *
 * ```ts
 * import { checkStore } from 'leash-kit/testing';
 * await checkStore(() => new MyStore(testDatabase));
 * ```
 *
 * It throws an `AssertionError` naming the first rule that does not hold.
 */
import assert from 'node:assert/strict';

import type { Store } from './store.js';
import type { JsonObject } from './types.js';

/**
 * Runs the checks. `create` must return a fresh, empty store each time it is
 * called. Stores that have a `close` method are closed afterwards.
 */
export async function checkStore(create: () => Store | Promise<Store>): Promise<void> {
  const sections: Array<(store: Store) => Promise<void>> = [items, versions, isolation, listing, awkwardKeys, record, races];
  for (const section of sections) {
    const store = await create();
    try {
      await section(store);
    } finally {
      await store.close?.();
    }
  }
}

async function items(store: Store): Promise<void> {
  assert.equal(await store.get('a'), undefined, 'get of a key that was never written must answer undefined');
  assert.equal(await store.put('a', { n: 1 }, 5), false, 'put must refuse a key that does not exist when a version above 0 is expected');
  assert.equal(await store.get('a'), undefined, 'a refused put must not write anything');
  assert.equal(await store.put('a', { n: 1 }, 0), true, 'put with expected version 0 must create a key that does not exist');
  const first = await store.get('a');
  assert.ok(first, 'get must return what was put');
  assert.equal(first.key, 'a', 'get must return the key it was asked for');
  assert.deepEqual(first.value, { n: 1 }, 'get must return the value that was put');
  assert.ok(Number.isSafeInteger(first.version) && first.version > 0, 'a version must be a whole number above 0');

  assert.equal(await store.put('a', { n: 2 }, 0), false, 'put with expected version 0 must refuse a key that exists');
  assert.equal(await store.put('a', { n: 2 }, first.version + 1000), false, 'put must refuse a version that is not the current one');
  assert.deepEqual((await store.get('a'))?.value, { n: 1 }, 'a refused put must leave the value as it was');
  assert.equal(await store.put('a', { n: 2 }, first.version), true, 'put must accept the current version');
  const second = await store.get('a');
  assert.deepEqual(second?.value, { n: 2 }, 'get must return the value that was put last');
  assert.notEqual(second?.version, first.version, 'the version must change on every write');
  assert.equal(await store.put('a', { n: 3 }, first.version), false, 'put must refuse a version that has been replaced');

  assert.equal(await store.delete('a', first.version), false, 'delete must refuse a version that is not the current one');
  assert.deepEqual((await store.get('a'))?.value, { n: 2 }, 'a refused delete must leave the value in place');
  assert.equal(await store.delete('a', second!.version), true, 'delete must accept the current version');
  assert.equal(await store.get('a'), undefined, 'a deleted key must be gone');
  assert.equal(await store.delete('a', second!.version), false, 'delete of a key that is gone must answer false');
  assert.equal(await store.delete('never', 1), false, 'delete of a key that never existed must answer false');
}

async function versions(store: Store): Promise<void> {
  const seen = new Set<number>();
  for (let round = 0; round < 3; round++) {
    assert.equal(await store.put('k', { round }, 0), true, 'put with expected version 0 must create a key');
    let item = await store.get('k');
    assert.ok(item, 'get must return what was put');
    assert.ok(!seen.has(item.version), 'a key must never get the same version twice, also not after it was deleted and written again');
    seen.add(item.version);
    assert.equal(await store.put('k', { round, again: true }, item.version), true, 'put must accept the current version');
    item = await store.get('k');
    assert.ok(item, 'get must return what was put');
    assert.ok(!seen.has(item.version), 'a key must never get the same version twice');
    seen.add(item.version);
    assert.equal(await store.delete('k', item.version), true, 'delete must accept the current version');
  }
}

async function isolation(store: Store): Promise<void> {
  const value: JsonObject = { list: [1, 2], nested: { a: 'x' } };
  assert.equal(await store.put('v', value, 0), true, 'put must accept a value');
  (value.list as number[]).push(3);
  (value.nested as JsonObject).a = 'changed';
  const read = await store.get('v');
  assert.deepEqual(read?.value, { list: [1, 2], nested: { a: 'x' } }, 'changing an object after putting it must not change what is stored');
  (read!.value.list as number[]).push(4);
  assert.deepEqual((await store.get('v'))?.value, { list: [1, 2], nested: { a: 'x' } }, 'changing an object that get returned must not change what is stored');

  const awkward: JsonObject = {
    text: 'Zo\u00eb \u201cquoted\u201d \\ / \n tab\t \ud83d\udd11 \u0000 end',
    numbers: [0, -1, 1.5, 199.99, 1e21, 1e-7, 9007199254740991, -9007199254740991],
    flags: [true, false, null],
    empty: {},
    emptyList: [],
    deep: { a: { b: { c: { d: [{ e: 'f' }] } } } },
  };
  Object.defineProperty(awkward, '__proto__', { value: 'a key named __proto__', enumerable: true, writable: true, configurable: true });
  assert.equal(await store.put('w', awkward, 0), true, 'put must accept a value with text and numbers of every kind');
  const back = (await store.get('w'))?.value;
  assert.ok(back, 'get must return what was put');
  assert.deepEqual(Object.keys(back).sort(), Object.keys(awkward).sort(), 'every key of a value must come back, including one named __proto__');
  assert.equal(Object.getOwnPropertyDescriptor(back, '__proto__')?.value, 'a key named __proto__', 'a key named __proto__ must be stored like any other key');
  for (const key of ['text', 'numbers', 'flags', 'empty', 'emptyList', 'deep']) {
    assert.deepEqual(back[key], awkward[key], `the value under "${key}" must come back exactly as it was written`);
  }
}

async function listing(store: Store): Promise<void> {
  const all = ['grant/a/1', 'grant/a/2', 'grant/b/1', 'grant-id/x', 'Grant/a/1', 'grant/a%/1', 'grant/a_/1', 'usage/1'];
  for (const key of all) assert.equal(await store.put(key, { key }, 0), true, `put must accept the key ${JSON.stringify(key)}`);
  const keysOf = async (prefix: string) => (await store.list(prefix)).map((item) => item.key).sort();
  assert.deepEqual(await keysOf('grant/a/'), ['grant/a/1', 'grant/a/2'], 'list must return exactly the keys that start with the prefix');
  assert.deepEqual(await keysOf('grant/'), ['grant/a%/1', 'grant/a/1', 'grant/a/2', 'grant/a_/1', 'grant/b/1'], 'list must return exactly the keys that start with the prefix');
  assert.deepEqual(await keysOf('grant/a%'), ['grant/a%/1'], 'list must treat % as an ordinary character');
  assert.deepEqual(await keysOf('grant/a_'), ['grant/a_/1'], 'list must treat _ as an ordinary character');
  assert.deepEqual(await keysOf('Grant/'), ['Grant/a/1'], 'list must tell capital letters from small ones');
  assert.deepEqual(await keysOf('nothing/'), [], 'list must return nothing for a prefix no key starts with');
  assert.deepEqual(await keysOf(''), [...all].sort(), 'list with an empty prefix must return everything');
  const item = (await store.list('usage/'))[0];
  assert.deepEqual(item?.value, { key: 'usage/1' }, 'list must return the values');
  assert.equal(item?.version, (await store.get('usage/1'))?.version, 'list must return the same version as get');
}

async function awkwardKeys(store: Store): Promise<void> {
  const keys = ['a b', "it's", 'say "hi"', '\u00fcn\u00ef/\u03ba\u03bb\u03b5\u03b9\u03b4\u03af/\ud83d\udd11', 'a%2Fb', 'a\\b', 'tab\there', '\u00ff/x', 'x/\u00ff', '\ud83d\udd11/x'];
  for (const [index, key] of keys.entries()) {
    assert.equal(await store.put(key, { index }, 0), true, `put must accept the key ${JSON.stringify(key)}`);
  }
  for (const [index, key] of keys.entries()) {
    assert.deepEqual((await store.get(key))?.value, { index }, `get must find the key ${JSON.stringify(key)}`);
  }
  assert.deepEqual((await store.list('\u00fcn\u00ef/')).map((item) => item.key), ['\u00fcn\u00ef/\u03ba\u03bb\u03b5\u03b9\u03b4\u03af/\ud83d\udd11'], 'list must find the keys under a prefix beyond ASCII');
  assert.deepEqual((await store.list('\u00ff')).map((item) => item.key), ['\u00ff/x'], 'list must work for a prefix that ends in a character beyond ASCII');
  assert.deepEqual((await store.list('\ud83d\udd11')).map((item) => item.key), ['\ud83d\udd11/x'], 'list must find the keys under a prefix beyond ASCII');
  assert.equal(await store.get('A B'), undefined, 'keys must be told apart by capital and small letters');
}

async function record(store: Store): Promise<void> {
  assert.equal(await store.head('c'), undefined, 'head of a chain with no entries must answer undefined');
  assert.deepEqual(await store.read('c', 1, 10), [], 'read of a chain with no entries must answer an empty list');
  assert.deepEqual(await store.chains(), [], 'chains must be empty before anything was appended');
  assert.equal(await store.append('c', 2, { seq: 2 }), false, 'append must refuse position 2 in a chain with no entries');
  assert.equal(await store.append('c', 0, { seq: 0 }), false, 'append must refuse position 0');
  assert.equal(await store.append('c', 1, { seq: 1, text: 'one' }), true, 'append must accept position 1 in a chain with no entries');
  assert.equal(await store.append('c', 1, { seq: 1, text: 'other' }), false, 'append must refuse a position that is taken');
  assert.equal(await store.append('c', 3, { seq: 3 }), false, 'append must refuse a position that leaves a gap');
  assert.equal(await store.append('c', 2, { seq: 2, text: 'two' }), true, 'append must accept the next position');
  assert.equal(await store.append('c', 3, { seq: 3, text: 'three' }), true, 'append must accept the next position');
  assert.deepEqual(await store.head('c'), { seq: 3, text: 'three' }, 'head must return the last entry');
  assert.deepEqual(await store.read('c', 1, 10), [
    { seq: 1, text: 'one' },
    { seq: 2, text: 'two' },
    { seq: 3, text: 'three' },
  ], 'read must return the entries in order');
  assert.deepEqual(await store.read('c', 2, 1), [{ seq: 2, text: 'two' }], 'read must start at the position asked for and respect the limit');
  assert.deepEqual(await store.read('c', 4, 10), [], 'read beyond the last entry must answer an empty list');
  assert.deepEqual(await store.read('c', 1, 0), [], 'read with a limit of 0 must answer an empty list');

  // Chains do not share positions. Their names can be anything, including nothing.
  for (const chain of ['', 'tenant/with/slashes', '\u00dcn\u00ef \ud83d\udd11', 'C']) {
    assert.equal(await store.append(chain, 1, { chain }), true, `append must accept the chain name ${JSON.stringify(chain)}`);
    assert.deepEqual(await store.head(chain), { chain }, 'head must return the last entry of the chain it was asked for');
  }
  assert.deepEqual((await store.head('c'))?.seq, 3, 'chains must be told apart by capital and small letters');
  assert.deepEqual((await store.chains()).sort(), ['', 'C', 'c', 'tenant/with/slashes', '\u00dcn\u00ef \ud83d\udd11'].sort(), 'chains must name every chain that has entries');

  const entry: JsonObject = { seq: 4, input: { amount: 199.99, big: 1e21, text: 'Zo\u00eb \ud83d\udd11 \n', list: [null, true] } };
  assert.equal(await store.append('c', 4, entry), true, 'append must accept the next position');
  (entry.input as JsonObject).amount = 0;
  assert.deepEqual(
    await store.head('c'),
    { seq: 4, input: { amount: 199.99, big: 1e21, text: 'Zo\u00eb \ud83d\udd11 \n', list: [null, true] } },
    'an entry must come back exactly as it was written, whatever happens to the object afterwards',
  );
}

async function races(store: Store): Promise<void> {
  const creates = await Promise.all(Array.from({ length: 20 }, (_, n) => store.put('race', { n }, 0)));
  assert.equal(creates.filter(Boolean).length, 1, 'of many puts that expect the same version, exactly one must win');

  const item = await store.get('race');
  assert.ok(item, 'get must return what was put');
  const updates = await Promise.all(Array.from({ length: 20 }, (_, n) => store.put('race', { n, updated: true }, item.version)));
  assert.equal(updates.filter(Boolean).length, 1, 'of many puts that expect the same version, exactly one must win');

  const appends = await Promise.all(Array.from({ length: 20 }, (_, n) => store.append('race', 1, { n })));
  assert.equal(appends.filter(Boolean).length, 1, 'of many appends at the same position, exactly one must win');
  assert.equal((await store.read('race', 1, 10)).length, 1, 'only the append that won must be in the chain');
}
