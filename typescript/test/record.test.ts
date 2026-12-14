import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { canonicalize, sha256 } from '../src/canonical.js';
import { LeashError } from '../src/errors.js';
import { GENESIS, RecordLog, hashEntry, readKey, verifyEntries } from '../src/record.js';
import { MemoryStore } from '../src/stores/memory.js';
import type { Store } from '../src/store.js';
import type { JsonObject, RecordEntry } from '../src/types.js';

const KEY = 'a secret that is long enough';

function makeLog(options: { key?: string; store?: Store; onRecord?: (entry: RecordEntry) => void } = {}) {
  const store = options.store ?? new MemoryStore();
  let tick = 0;
  let id = 0;
  const key = readKey(options.key);
  const log = new RecordLog({
    store,
    now: () => new Date(Date.UTC(2026, 11, 11, 10, 0, tick++)),
    newId: (prefix) => `${prefix}${String(++id).padStart(4, '0')}`,
    onError: (error) => {
      throw error;
    },
    ...(key === undefined ? {} : { key }),
    ...(options.onRecord === undefined ? {} : { onRecord: options.onRecord }),
  });
  return { store, log };
}

async function fill(log: RecordLog, count: number, chain = '') {
  const entries: RecordEntry[] = [];
  for (let n = 1; n <= count; n++) {
    entries.push(await log.append(chain, { type: 'action.denied', agent: 'agent-1', user: 'user-1', action: 'pay', input: { n, amount: 199.99 } }));
  }
  return entries;
}

/** A store's operations as plain functions, so that a test can replace one of them. */
function bound(store: Store): Store {
  return {
    get: (key) => store.get(key),
    put: (key, value, expectedVersion) => store.put(key, value, expectedVersion),
    delete: (key, expectedVersion) => store.delete(key, expectedVersion),
    list: (prefix) => store.list(prefix),
    append: (chain, seq, entry) => store.append(chain, seq, entry),
    head: (chain) => store.head(chain),
    read: (chain, fromSeq, limit) => store.read(chain, fromSeq, limit),
    chains: () => store.chains(),
  };
}

const copy = (entries: RecordEntry[]) => JSON.parse(JSON.stringify(entries)) as Array<Record<string, any>>;

describe('the record', () => {
  it('numbers entries from 1 and links each to the one before', async () => {
    const { log } = makeLog();
    const entries = await fill(log, 3);
    assert.deepEqual(entries.map((entry) => entry.seq), [1, 2, 3]);
    assert.equal(entries[0]?.prev, GENESIS);
    assert.equal(entries[1]?.prev, entries[0]?.hash);
    assert.equal(entries[2]?.prev, entries[1]?.hash);
    assert.deepEqual(entries.map((entry) => entry.id), ['ev_0001', 'ev_0002', 'ev_0003']);
    assert.deepEqual(entries[0], {
      v: 1,
      chain: '',
      seq: 1,
      id: 'ev_0001',
      time: '2026-12-11T10:00:00.000Z',
      type: 'action.denied',
      agent: 'agent-1',
      user: 'user-1',
      action: 'pay',
      input: { n: 1, amount: 199.99 },
      prev: GENESIS,
      alg: 'sha256',
      hash: entries[0]?.hash,
    });
  });

  it('hashes the canonical form of everything but the hash itself', async () => {
    const { log } = makeLog();
    const [entry] = await fill(log, 1);
    const { hash, ...body } = entry!;
    assert.equal(hash, sha256(canonicalize(body as unknown as JsonObject)));
    assert.equal(hashEntry(entry as unknown as JsonObject), hash);
  });

  it('keeps a separate chain for each tenant', async () => {
    const { log } = makeLog();
    await fill(log, 2, 'acme');
    await fill(log, 1, 'globex');
    assert.deepEqual(await log.tenants(), ['acme', 'globex']);
    assert.equal((await log.read({ tenantId: 'acme' })).length, 2);
    assert.equal((await log.read({ tenantId: 'globex' }))[0]?.seq, 1);
    assert.equal((await log.read({ tenantId: 'globex' }))[0]?.chain, 'globex');
    assert.equal((await log.read()).length, 0);
  });

  it('drops fields that are undefined and cleans what it is given', async () => {
    const { log } = makeLog();
    const entry = await log.append('', { type: 'action.denied', agent: 'a', tenant: undefined, input: { when: new Date(0), skip: undefined, big: 10n ** 20n } as never });
    assert.ok(!('tenant' in entry));
    assert.deepEqual(entry.input, { when: '1970-01-01T00:00:00.000Z', big: 1e20 });
    // A number that JSON would not hold exactly is not written down as some other number.
    await assert.rejects(log.append('', { type: 'action.denied', input: { odd: 10n ** 20n + 1n } as never }), /beyond what a JSON number holds exactly/);
    assert.equal((await log.read()).length, 1);
    assert.ok((await log.verify()).ok);
  });

  it('hands every new entry to onRecord, and survives onRecord failing', async () => {
    const seen: number[] = [];
    const errors: unknown[] = [];
    const store = new MemoryStore();
    const log = new RecordLog({
      store,
      now: () => new Date(),
      onRecord: (entry) => {
        seen.push(entry.seq);
        if (entry.seq === 2) throw new Error('listener broke');
      },
      onError: (error) => errors.push(error),
    });
    await fill(log, 3);
    assert.deepEqual(seen, [1, 2, 3]);
    assert.equal(errors.length, 1);
    assert.ok((await log.verify()).ok);
  });

  it('reads with filters', async () => {
    const { log } = makeLog();
    await log.append('', { type: 'grant.created', agent: 'a1', grant: 'g1' });
    await log.append('', { type: 'action.denied', agent: 'a2', grant: 'g2' });
    await log.append('', { type: 'action.allowed', agent: 'a1', grant: 'g1' });
    await log.append('', { type: 'action.completed', agent: 'a1', grant: 'g1' });
    const seqs = async (query: Parameters<RecordLog['read']>[0]) => (await log.read(query)).map((entry) => entry.seq);
    assert.deepEqual(await seqs({}), [1, 2, 3, 4]);
    assert.deepEqual(await seqs({ agentId: 'a1' }), [1, 3, 4]);
    assert.deepEqual(await seqs({ grantId: 'g2' }), [2]);
    assert.deepEqual(await seqs({ types: ['action.allowed', 'action.denied'] }), [2, 3]);
    assert.deepEqual(await seqs({ fromSeq: 3 }), [3, 4]);
    assert.deepEqual(await seqs({ limit: 2 }), [1, 2]);
    assert.deepEqual(await seqs({ limit: 0 }), []);
    assert.deepEqual(await seqs({ since: '2026-12-11T10:00:01Z' }), [2, 3, 4]);
    assert.deepEqual(await seqs({ since: new Date(Date.UTC(2026, 11, 11, 10, 0, 1)), until: '2026-12-11T11:00:03+01:00' }), [2, 3]);
  });

  it('reads and checks records longer than one page', async () => {
    const { log } = makeLog();
    await fill(log, 1203);
    const entries = await log.read();
    assert.equal(entries.length, 1203);
    assert.equal(entries.at(-1)?.seq, 1203);
    const result = await log.verify();
    assert.deepEqual([result.ok, result.checked, result.firstSeq, result.head?.seq], [true, 1203, 1, 1203]);
    let lines = 0;
    for await (const line of log.export()) {
      lines += 1;
      assert.ok(line.endsWith('\n'));
    }
    assert.equal(lines, 1203);
  });

  it('gives each of several writers its own position', async () => {
    const { log } = makeLog();
    await Promise.all(Array.from({ length: 40 }, (_, n) => log.append('', { type: 'action.denied', agent: `a${n}` })));
    const result = await log.verify();
    assert.deepEqual([result.ok, result.checked], [true, 40]);
  });

  it('gives up, without writing, when the store never accepts', async () => {
    const store = new MemoryStore();
    store.append = async () => false;
    const log = new RecordLog({ store, now: () => new Date(), onError: () => {} });
    await assert.rejects(log.append('', { type: 'action.denied' }), (error: unknown) => error instanceof LeashError && error.code === 'conflict');
  });
});

describe('checking the record', () => {
  it('passes an untouched record and reports its last entry', async () => {
    const { log } = makeLog();
    const entries = await fill(log, 5);
    const result = verifyEntries(entries);
    assert.deepEqual(result, { ok: true, chain: '', checked: 5, firstSeq: 1, head: { seq: 5, hash: entries[4]!.hash }, problems: [] });
    assert.deepEqual(await log.verify(), result);
    assert.deepEqual(await log.checkpoint(), { seq: 5, hash: entries[4]!.hash });
  });

  it('passes an empty record', async () => {
    const { log } = makeLog();
    assert.deepEqual(await log.verify(), { ok: true, chain: '', checked: 0, firstSeq: 0, problems: [] });
    assert.equal(await log.checkpoint(), undefined);
  });

  it('notices a changed entry', async () => {
    const { log } = makeLog();
    const entries = copy(await fill(log, 5));
    entries[2]!.input.amount = 1.99;
    const result = verifyEntries(entries);
    assert.equal(result.ok, false);
    assert.deepEqual(result.problems, [{ seq: 3, problem: 'the hash does not match the content: the entry was changed' }]);
  });

  it('notices a changed entry whose hash was recomputed', async () => {
    const { log } = makeLog();
    const entries = copy(await fill(log, 5));
    entries[2]!.input.amount = 1.99;
    entries[2]!.hash = hashEntry(entries[2] as JsonObject);
    const result = verifyEntries(entries);
    assert.deepEqual(result.problems, [{ seq: 4, problem: 'the entry does not point at the entry before it: something was changed, removed or inserted' }]);
  });

  it('notices a removed entry, an inserted entry and entries out of order', async () => {
    const { log } = makeLog();
    const entries = copy(await fill(log, 5));

    const removed = [entries[0], entries[1], entries[3], entries[4]];
    assert.deepEqual(verifyEntries(removed).problems, [
      { seq: 4, problem: 'position 3 was expected here: an entry is missing, repeated or out of order' },
      { seq: 4, problem: 'the entry does not point at the entry before it: something was changed, removed or inserted' },
    ]);

    const repeated = [entries[0], entries[1], entries[1], entries[2]];
    assert.equal(verifyEntries(repeated).ok, false);

    const swapped = [entries[0], entries[2], entries[1], entries[3]];
    assert.equal(verifyEntries(swapped).ok, false);

    const forged: Record<string, any> = { ...entries[1], seq: 2, id: 'ev_forged', agent: 'someone-else' };
    forged.hash = hashEntry(forged as JsonObject);
    assert.equal(verifyEntries([entries[0], forged, entries[2]]).ok, false);
  });

  it('notices any single field that was altered, added or removed', async () => {
    const { log } = makeLog();
    const entries = copy(await fill(log, 3));
    for (const field of ['seq', 'id', 'time', 'type', 'agent', 'user', 'action', 'prev', 'chain', 'v']) {
      const changed = copy(entries as never);
      changed[1]![field] = field === 'seq' || field === 'v' ? 99 : `${changed[1]![field]}x`;
      assert.equal(verifyEntries(changed).ok, false, `a changed "${field}" must be noticed`);
    }
    const added = copy(entries as never);
    added[1]!.approval = 'ap_sneaked_in';
    assert.equal(verifyEntries(added).ok, false);
    const dropped = copy(entries as never);
    delete dropped[1]!.agent;
    assert.equal(verifyEntries(dropped).ok, false);
  });

  it('cannot tell, on its own, that entries were cut off the end; a checkpoint can', async () => {
    const { log } = makeLog();
    const entries = await fill(log, 5);
    const checkpoint = { seq: 5, hash: entries[4]!.hash };
    const cut = entries.slice(0, 3);
    assert.equal(verifyEntries(cut).ok, true);
    assert.deepEqual(verifyEntries(cut, { expect: checkpoint }).problems, [
      { seq: 0, problem: 'the record ends at position 3, before the checkpoint at 5: entries were removed from the end' },
    ]);
    assert.equal(verifyEntries(entries, { expect: checkpoint }).ok, true);
    assert.equal((await log.verify({ expect: checkpoint })).ok, true);
  });

  it('notices, with a checkpoint, a record that was rewritten from start to end', async () => {
    const original = makeLog();
    const entries = await fill(original.log, 4);
    const checkpoint = { seq: 4, hash: entries[3]!.hash };

    // Someone who can write to the store builds a different, internally consistent history.
    const rewritten = makeLog();
    await rewritten.log.append('', { type: 'action.denied', agent: 'agent-1', user: 'user-1', action: 'pay', input: { n: 1, amount: 0.01 } });
    const forged = [...(await rewritten.log.read()), ...(await fill(rewritten.log, 3))];
    assert.equal(verifyEntries(forged).ok, true, 'without a checkpoint the forgery looks fine: this is the limit of a hash chain');
    assert.deepEqual(verifyEntries(forged, { expect: checkpoint }).problems, [
      { seq: 4, problem: 'the entry differs from the checkpoint: the record was rewritten after the checkpoint was taken' },
    ]);
  });

  it('checks a slice only as far as it can', async () => {
    const { log } = makeLog();
    const entries = await fill(log, 6);
    const slice = entries.slice(3);
    assert.deepEqual(verifyEntries(slice).problems, [
      { seq: 4, problem: 'the entries start at position 4, so their link to the entries before them was not checked' },
    ]);
    assert.equal(verifyEntries(slice, { after: { seq: 3, hash: entries[2]!.hash } }).ok, true);
    assert.deepEqual(verifyEntries(slice, { after: { seq: 3, hash: entries[1]!.hash } }).problems, [
      { seq: 4, problem: 'the entry does not follow the checkpoint given as "after"' },
    ]);
  });

  it('refuses a checkpoint that cannot be one, instead of quietly never meeting it', async () => {
    const { log } = makeLog();
    const entries = await fill(log, 3);
    const hash = entries[2]!.hash;
    const bad = [{ seq: 0, hash }, { seq: -1, hash }, { seq: 1.5, hash }, { seq: 2 ** 53, hash }, { seq: '3', hash }, { seq: 3 }, { seq: 3, hash: 7 }, 'x', 3, []];
    for (const checkpoint of bad) {
      for (const name of ['expect', 'after'] as const) {
        assert.throws(
          () => verifyEntries(entries, { [name]: checkpoint as never }),
          (error: unknown) => error instanceof LeashError && error.code === 'invalid_request' && error.message === `${name} must be a checkpoint: a position (seq) and a hash`,
          `${name}: ${JSON.stringify(checkpoint)}`,
        );
      }
    }
    await assert.rejects(log.verify({ expect: { seq: 0, hash } }), /expect must be a checkpoint/);
    // Nothing given is nothing asked.
    assert.equal(verifyEntries(entries, { expect: undefined, after: null as never }).ok, true);
    assert.equal(verifyEntries(entries, { expect: { seq: 3, hash } }).ok, true);
  });

  it('does not build on a last entry whose position is not one', async () => {
    for (const seq of [0, -4, 1.5, 2 ** 53, Number.NaN, '7', undefined]) {
      const store = new MemoryStore();
      const { log } = makeLog({ store: { ...bound(store), head: async () => ({ seq, hash: GENESIS }) as JsonObject } });
      await assert.rejects(
        log.append('', { type: 'action.denied', agent: 'agent-1', user: 'user-1', action: 'pay' }),
        (error: unknown) => error instanceof LeashError && error.code === 'store' && /last entry of the record is not in the expected form/.test(error.message),
        String(seq),
      );
      assert.deepEqual(await store.read('', 1, 10), [], 'nothing was added');
    }
  });

  it('stops at the number of entries asked for, read as a list or one at a time', async () => {
    const { log } = makeLog();
    await fill(log, 7);
    const seqs = async (query: Parameters<RecordLog['entries']>[0]) => {
      const found: number[] = [];
      for await (const entry of log.entries(query)) found.push(entry.seq);
      return found;
    };
    assert.deepEqual(await seqs({ limit: 2 }), [1, 2]);
    assert.deepEqual(await seqs({ limit: 2, fromSeq: 5 }), [5, 6]);
    assert.deepEqual(await seqs({ limit: 0 }), []);
    assert.deepEqual(await seqs({}), [1, 2, 3, 4, 5, 6, 7]);
    assert.deepEqual((await log.read({ limit: 3 })).map((entry) => entry.seq), [1, 2, 3]);
    assert.deepEqual(await log.read({ limit: 0 }), []);
  });

  it('reports what is not an entry at all', () => {
    assert.equal(verifyEntries(['text']).ok, false);
    assert.equal(verifyEntries([null]).ok, false);
    assert.equal(verifyEntries([{ seq: 'one' }]).ok, false);
    assert.equal(verifyEntries([{ v: 1, chain: '', seq: 1, prev: GENESIS, alg: 'md5', hash: 'f'.repeat(64) }]).ok, false);
    assert.equal(verifyEntries([{ v: 2, chain: '', seq: 1, prev: GENESIS, alg: 'sha256', hash: 'f'.repeat(64) }]).ok, false);
  });

  it('lists at most twenty problems and says how many more there are', async () => {
    const { log } = makeLog();
    const entries = copy(await fill(log, 30));
    for (const entry of entries) entry.agent = 'changed';
    const result = verifyEntries(entries);
    assert.equal(result.problems.length, 21);
    assert.deepEqual(result.problems.at(-1), { seq: 0, problem: '10 further problems are not listed' });
  });
});

describe('a record written with a key', () => {
  it('signs every entry, and checks only with the same key', async () => {
    const { log } = makeLog({ key: KEY });
    const entries = await fill(log, 3);
    assert.ok(entries.every((entry) => entry.alg === 'hmac-sha256'));
    assert.equal((await log.verify()).ok, true);
    assert.equal(verifyEntries(entries, { key: KEY }).ok, true);
    assert.equal(verifyEntries(entries, { key: new TextEncoder().encode(KEY) }).ok, true);

    const wrongKey = verifyEntries(entries, { key: 'another secret, also long enough' });
    assert.equal(wrongKey.ok, false);
    assert.equal(wrongKey.problems[0]?.problem, 'the hash does not match the content: the entry was changed');

    const noKey = verifyEntries(entries);
    assert.equal(noKey.ok, false);
    assert.equal(noKey.problems[0]?.problem, 'the entry is signed with a key, and no key was given to check it with');
  });

  it('cannot be rewritten by someone who lacks the key', async () => {
    const { log } = makeLog({ key: KEY });
    const entries = copy(await fill(log, 3));
    // The forger rewrites the whole record with plain hashes, which need no key.
    let prev = GENESIS;
    for (const entry of entries) {
      entry.input.amount = 0.01;
      entry.alg = 'sha256';
      entry.prev = prev;
      entry.hash = hashEntry(entry as JsonObject);
      prev = entry.hash;
    }
    assert.equal(verifyEntries(entries).ok, true, 'the forgery is consistent on its own terms');
    const result = verifyEntries(entries, { key: KEY });
    assert.equal(result.ok, false);
    assert.equal(result.problems[0]?.problem, 'the entry is not signed with the key, although a key was given');
  });

  it('refuses a key that is too short to be a secret', () => {
    assert.throws(() => readKey('short'), (error: unknown) => error instanceof LeashError && error.code === 'invalid_request');
    assert.throws(() => readKey(new Uint8Array(8)), LeashError);
    assert.equal(readKey(undefined), undefined);
    assert.equal(readKey(new Uint8Array(16))?.length, 16);
  });
});
