# The record

Every grant, every decision by a person and every call by an agent becomes
an entry in the record. (One exception: a call that is repeated while its
request is still waiting for a person adds nothing new.) This page says what
is in it, how to read and export it, how to check it, and exactly what a
check does and does not prove.

The exact format is [spec/record-format.md](../spec/record-format.md).

## What is in it

One entry, as exported (broken over lines here; in the file it is one line):

```json
{"action":"payments.create","agent":"books-assistant","alg":"sha256",
 "approval":"ap_7a7e6ce0ce4522295ab7480130d9b8a2","approvedBy":"ada","chain":"",
 "grant":"gr_96a1222ff0df6a1a490a5ad37b1363fd",
 "hash":"9d4af06c955dde9aea3685c4c1bcd73c8cafcbb14ef6df196c6b85d55e7f5c46",
 "id":"ev_f50be65dacf953996357e333d07f3807",
 "input":{"amount":1200,"supplier":"Nordwind Logistik"},
 "inputDigest":"6e7fda9f07b5679f23bcf1fe90b6c05a1e58975a8be5a63744fd4e32ff218183",
 "prev":"f312020d403e06e21d0a5726d7b9105f3deaed1121d50a468bf02e6fc4a1cbaa",
 "rule":3,"seq":9,"time":"2026-12-14T08:38:51.480Z","type":"action.allowed","user":"ada","v":1}
```

It says: agent `books-assistant`, acting for `ada`, was let through to
`payments.create` with this input, by rule 3 of its grant, after `ada`
approved request `ap_7a7e…`. It is entry 9, and `prev` is the hash of
entry 8.

| Type | Written when |
| --- | --- |
| `grant.created`, `grant.updated` | A grant is given or changed. The entry holds the rules and limits from then on, so the record tells what an agent was permitted at any moment. |
| `grant.suspended`, `grant.resumed`, `grant.revoked` | The grant is paused, let work again, or ended. With who did it and why. |
| `approval.requested` | A call needs a person, and a request is opened. |
| `approval.approved`, `approval.rejected` | A person decides. With who, and their note. |
| `approval.cancelled`, `approval.expired` | The grant was revoked, or nobody decided in time. |
| `action.denied` | A call is refused. With the reason: a code, a sentence, and the rule or limit that decided. |
| `action.allowed` | A call is let through. Written **before** the action runs. |
| `action.completed`, `action.failed`, `action.released` | How it ended. `ref` points at the `action.allowed` entry. |

Two things follow from the order of writing:

- **No record, no action.** If `action.allowed` cannot be written, the
  action does not run.
- An `action.allowed` with nothing referring to it means the product never
  reported how the action ended: the process died, or the closing entry
  could not be written.

Each customer account (tenant) has its own record. A product without
accounts has one.

## Reading it

```ts
await leash.record.read({ tenantId: 'acme', agentId: 'books-assistant', since: lastWeek, limit: 500 });
for await (const entry of leash.record.entries({ tenantId: 'acme', types: ['action.denied'] })) { /* ... */ }
await leash.record.tenants(); // the accounts that have a record
```

```python
leash.record.read(tenant_id="acme", agent_id="books-assistant", since=last_week, limit=500)
for entry in leash.record.entries(tenant_id="acme", types=["action.denied"]):
    ...
leash.record.tenants()
```

You can filter by agent, grant, entry types and time, and start at a
position (`fromSeq`, `from_seq`). `read` returns a list; `entries` goes
through a long record without holding it in memory.

`onRecord` (`on_record`) is called with every entry as it is written. Use it
to raise alerts, or to copy entries to the log system you already have.

## Exporting it

```ts
for await (const line of leash.record.export({ tenantId: 'acme' })) file.write(line);
```

```python
with open("acme.jsonl", "w", encoding="utf-8", newline="") as file:
    for line in leash.record.export(tenant_id="acme"):
        file.write(line)
```

The export is one entry per line, in the order they were written. Each line
ends with a line feed. Write the lines as they are: in Python, open the file
with `newline=""` so that Windows does not change the line ends. (A changed
line end does not break the check, but an unchanged file is easier to
compare.)

## Checking it

Anyone who has the file can check it. They need neither your product nor
your database.

```
$ leash-kit verify record.jsonl
record.jsonl: 15 entries (no tenant), positions 1 to 15.
INTACT. Every entry matches its hash and follows the entry before it.
Checkpoint: 15:528ce1b2bd8ef560dd0506db6b5b2a901de354ac82a90ca14b89b4b3e1c217f9
Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to
--expect later proves that nothing up to this point was changed or removed.
```

`leash-kit verify` comes with both packages (`npx leash-kit verify`, or
`python -m leash_kit verify`). Its exit code is 0 for an intact record, 1
for one that is not, and 2 when the check could not be run. `--json` prints
the result for a program to read.

From code:

```ts
import { verifyEntries } from 'leash-kit';

const stored = await leash.record.verify({ tenantId: 'acme' });  // the record as stored
const copy = verifyEntries(entries, { expect: checkpoint });     // any list of entries
// { ok, chain, checked, firstSeq, head: { seq, hash }, problems: [{ seq, problem }] }
```

```python
from leash_kit import verify_entries

stored = leash.record.verify(tenant_id="acme")
copy = verify_entries(entries, expect=checkpoint)
```

The check recomputes every hash, and checks that every entry points at the
one before it and that the positions run 1, 2, 3 with no gaps.

## What a check proves

**A check that passes proves that the entries agree with each other.** No
entry was edited. None was removed from the middle, inserted or reordered.

**It does not prove that the record is complete, or that it is the
original.** Two changes leave a record behind that still passes:

1. **Cutting entries off the end.** The last three things the agent did are
   gone, and what is left is consistent.
2. **Rewriting the whole record.** Someone who can write to your database
   writes a new record from the first entry on, with new hashes.

Both are closed by a **checkpoint**.

### Checkpoints

A checkpoint is the position and the hash of the last entry at one moment:

```
15:528ce1b2bd8ef560dd0506db6b5b2a901de354ac82a90ca14b89b4b3e1c217f9
```

Because every entry carries the hash of the one before it, this one line
vouches for all 15 entries. Give it to the check later, and the check fails
unless the record still holds exactly that hash at that position:

```
$ leash-kit verify record.jsonl --expect 15:528ce1b2bd8ef560dd0506db6b5b2a901de354ac82a90ca14b89b4b3e1c217f9
record.jsonl: 12 entries (no tenant), positions 1 to 12.
NOT INTACT.
  the record ends at position 12, before the checkpoint at 15: entries were removed from the end
```

A checkpoint is only worth something **kept where the keeper of the record
cannot change it**. If it lies in the same database, whoever rewrites the
record rewrites the checkpoint too. Places that work:

- another system, run by other people;
- an e-mail to the customer or to an auditor, every night;
- a line in a log that cannot be changed afterwards;
- the customer's own systems, fetched by them.

```ts
const checkpoint = await leash.record.checkpoint({ tenantId: 'acme' }); // undefined for an empty record
await elsewhere.save('acme', checkpoint);

// later
const check = await leash.record.verify({ tenantId: 'acme', expect: await elsewhere.latest('acme') });
if (!check.ok) alert(check.problems);
```

```python
checkpoint = leash.record.checkpoint(tenant_id="acme")  # None for an empty record
elsewhere.save("acme", checkpoint)

check = leash.record.verify(tenant_id="acme", expect=elsewhere.latest("acme"))
```

A checkpoint protects everything up to its position. What was written after
it is protected by the next one, so take them on a schedule: every night is
a reasonable start, more often for a busy account. The entries written since
the last checkpoint are the ones a person with access to the database could
still remove without trace.

### A signing key

Without a key, entries are hashed with SHA-256. Anyone can check them, and
anyone who can write to the database can also write entries that pass.

With `recordKey` (`record_key`), entries are signed with HMAC-SHA-256:

```ts
const leash = new Leash({ store, recordKey: process.env.LEASH_RECORD_KEY });
```

- Someone who can write to the database but **does not have the key**
  cannot write or change an entry so that it passes.
- A check needs the key: `leash-kit verify record.jsonl --key-env LEASH_RECORD_KEY`
  reads it from an environment variable (`--key-hex-env` for a key given as
  hex digits), and `verifyEntries(entries, { key })` takes it directly.
  A check with a key refuses entries that are not signed, so signed entries
  cannot be swapped for unsigned ones.
- Whoever you give the key to can check the record, and could also forge
  one. An auditor who must not be able to forge needs checkpoints instead,
  which need no secret.

The key is at least 16 bytes; 32 random bytes is a good key. Keep it apart
from the database, where you keep your other secrets.

**There is no changing the key in this version.** A record is checked with one key.
Choose whether to sign before the first entry, and keep the key for as long
as you keep the record.

A key and checkpoints do different things, and a careful product uses both:
the key stops someone who reached the database only, and a checkpoint kept
elsewhere stops someone who reached the database and the key.

## What is kept of a call

For each call the record keeps:

- **`input`**: what the agent sent.
- **`args`**: what the rules looked at, when the action has an `args`
  function. Otherwise the rules saw the input, and it is not written twice.
- **`inputDigest`**: a fingerprint, the SHA-256 of the action, the real
  input and the real `args`. An approval is tied to it.

Two things can make the kept `input` less than the real one:

- An action's **`redact`** function. The record, and the approval request a
  person sees, hold what it returns.
- **Size.** An input over 32,768 bytes (`maxStoredInputBytes`,
  `max_stored_input_bytes`) is replaced by
  `{"_omitted": "too large to keep", "bytes": 48211}`.

In both cases the fingerprint still covers the real input. That is what lets
someone who has the original prove that it is the one on record.

**It is also a limit on `redact`.** A fingerprint does not hide a value that
is easy to guess. If the only thing taken out is a four-digit PIN, someone
with the record can try all ten thousand and see which one gives the
fingerprint. Redacting works for values that are long and random (a token,
a card number together with other unknown fields) and fails for values that
are short or come from a small list.

For a secret of that kind, do not let it be part of the call the kit sees.
In Python, the guard's `input` option chooses what the kit treats as the
call's input. In TypeScript, call `leash.run` yourself with the input you
want judged and recorded. The approval is then tied to that input, and no
longer to the part you left out.

What `args` returns does not pass through `redact`. Leave secrets out of it.
(It is subject to the same size limit as the input.)

## Keeping the record

- The record grows by one or two entries per call, and a few more when a
  person is asked. Plan for its size as you do for any log.
- **The kit never trims the record, and this version has no way to trim it.** Do
  not delete entries from the store: a record that no longer starts at
  entry 1, or has a hole, does not pass the check of the stored record. You
  can export a record, check the export and archive the file at any time;
  the stored record stays whole.
- The record holds what your agents were sent, including personal data that
  was in the inputs. `redact` and your own retention rules decide how much.
- Back the store up. A lost record cannot be rebuilt from anything else.
