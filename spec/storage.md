# What the kit stores, and where

Version 1.

The kit keeps grants, approval requests, running totals and the record in a
**store**. The TypeScript and the Python library use the same layout, so both
can work on one store at the same time. This document describes the layout,
and what a store must guarantee, for anyone who writes a store on their own
database or reads the kit's data with other software.

`spec/vectors/names.json` holds keys, and the two scenario files hold whole
stores as they stand after a known sequence of calls.

## 1. The store

A store holds two kinds of thing.

**Items.** A JSON object under a key, with a version.

- A version is a whole number above 0. It changes on every write, and a key
  never gets the same version twice, also not after it was deleted and
  written again.
- A write names the version it expects (0 for "the key must not exist yet")
  and changes nothing if the item's version is different. Of several writes
  that expect the same version, exactly one succeeds.
- Items can be listed by the start of their key.

**Chains.** For each chain, entries at positions 1, 2, 3 and so on.

- An entry is accepted only at the next free position. Of several entries
  offered for the same position, exactly one is accepted.
- An entry is never changed or removed.

The eight operations are `get`, `put`, `delete`, `list`, `append`, `head`,
`read` and `chains`. Their exact signatures are in `typescript/src/store.ts`
and `python/src/leash_kit/store.py`.

Everything the kit promises under load rests on those two "exactly one"
guarantees: a limit that is never overshot, an approval that is used once,
positions in the record that are never used twice.

A store MUST also:

- Return values equal to what was written: text, numbers, `true`, `false`
  and `null` as they were, keys told apart by case.
- **Show a write to every reader as soon as it has succeeded.** The off
  switch works by writing the grant; the next call, on whatever server it
  arrives, must read the grant as revoked. A database replica that lags
  behind does not give this. Read from the primary.

Both libraries ship a check that exercises these rules against any store:
`checkStore` in `leash-kit/testing`, `check_store` in `leash_kit.testing`.

## 2. Keys

| Key | Holds |
| --- | --- |
| `grant/<tenant>/<agent>/<user>` | The grant this agent holds for this person. |
| `grant-id/<grant id>` | `{"key": "<the grant's key>"}`, to find a grant by its id. |
| `usage/<grant id>` | The grant's running totals. |
| `approval/<tenant>/<grant id>/<fingerprint>` | The approval request for one exact call. |
| `approval-id/<approval id>` | `{"key": "<the request's key>"}`, to find a request by its id. |

`<tenant>` is empty for a product without tenants, so such a grant's key
starts `grant//`.

Ids come from the product and may contain any character, so inside a key
every `%` in an id is written `%25` and every `/` is written `%2F`. Nothing
else is changed. The agent `https://agents.example/books` gives the key part
`https:%2F%2Fagents.example%2Fbooks`.

An id from outside (an agent, a person, a tenant, whoever decides something)
is 1 to 200 characters, with no control characters (U+0000 to U+001F, U+007F).
Characters are counted as Unicode code points.

A chain is named by the tenant's id as it is, without escaping. The chain of
a product without tenants is `""`.

**One live grant per agent and person.** The grant's key holds no grant id,
so an agent holds at most one grant for a person in a tenant. A new grant can
take the place of one that is revoked or expired; the old grant's pointer
and totals are then removed and its open requests cancelled. The record keeps
what happened to it.

## 3. A grant

```json
{
  "v": 1,
  "id": "gr_3f9c2a7d41e85b06c9d2f1a47e30b8d5",
  "agentId": "agent-books",
  "userId": "user-ada",
  "tenantId": "acme",
  "label": "Bookkeeping assistant",
  "rules": [{"action": ["invoices.read"], "effect": "allow"}],
  "limits": [{"action": ["*"], "max": 100, "per": "day"}],
  "status": "active",
  "expiresAt": "2027-01-31T00:00:00.000Z",
  "createdAt": "2026-12-11T09:00:00.000Z",
  "createdBy": "user-ada",
  "updatedAt": "2026-12-11T09:00:00.000Z"
}
```

`tenantId`, `label` and `expiresAt` are left out when there is none. `rules`
and `limits` are in the stored form of [policy.md](policy.md).

`status` is `active`, `suspended` or `revoked`. Once it has been changed,
`statusAt`, `statusBy` and, if a reason was given, `statusReason` say when,
by whom and why.

A grant is **in force** when its status is `active` and the time is before
`expiresAt`. Expiry is not a status: an expired grant keeps the status it
had.

A reader MUST check the rules and limits of a grant as it reads them, by the
rules of [policy.md](policy.md), and MUST refuse a grant whose rules or
limits do not pass. A stored rule is never half understood.

```
active  <->  suspended
   \           /
    v         v
     revoked          (final)
```

## 4. Running totals

```json
{
  "v": 1,
  "counters": {
    "54338deb2d8b4ce9": {"window": "2026-12-11", "used": "37000000"}
  }
}
```

One counter per limit, under the limit's name ([policy.md](policy.md),
"Running totals"): the period it was last used in, and how much was used in
it, in millionths, as a string of digits. The example is the grant above
after 37 calls on 11 December. A counter whose `window` is not the current
period counts as zero.

## 5. An approval request

```json
{
  "v": 1,
  "id": "ap_8a1f04c2e97b4d63b05c7e2f19a4d8c0",
  "grantId": "gr_3f9c2a7d41e85b06c9d2f1a47e30b8d5",
  "agentId": "agent-books",
  "userId": "user-ada",
  "tenantId": "acme",
  "action": "payments.create",
  "input": {"supplier": "Hartmann GmbH", "amount": 1200},
  "inputDigest": "c65ce00e91b478e8f4681c5f0e0f66164f08bd29d373ed1b7fa3f7bd31ec4b69",
  "summary": "Pay 1200.00 EUR to Hartmann GmbH",
  "rule": 3,
  "reason": "Rule 3 of the grant asks for a person's approval of \"payments.create\".",
  "status": "pending",
  "requestedAt": "2026-12-11T09:05:00.000Z",
  "expiresAt": "2026-12-12T09:05:00.000Z"
}
```

`input`, `args` and `inputDigest` are as in section 6 of
[record-format.md](record-format.md). `summary` is there when the product
describes the action in words.

The key ends in the call's fingerprint, so there is one request per exact
call and grant, and an identical call finds it.

| `status` | Meaning | What the next identical call gets |
| --- | --- | --- |
| `pending` | Waiting for a person. | "pending", with this request |
| `approved` | A person said yes. `decidedAt`, `decidedBy`, `note`. | It is let through, and the request becomes `used` |
| `rejected` | A person said no. `decidedAt`, `decidedBy`, `note`. | It is refused, until `expiresAt`; after that, a new request |
| `used` | The approval was spent on a call. `usedAt`. | A new request |
| `expired` | `expiresAt` passed while it was `pending` or `approved`. | A new request |
| `cancelled` | The grant was revoked or replaced. | Refused, because the grant is gone |

`expiresAt` is set when the request is made and is not moved by the
decision: it bounds both how long a person has to decide and how long an
approval can be used.

Marking a request `used` is a write that expects the version read when the
approval was found. Two identical calls that arrive together therefore
cannot both spend it.

A request is marked `expired` by the first read that finds it out of time.
Listing requests also removes every request, whatever its status, whose
`expiresAt` lies more than one further lifetime in the past, together with
its pointer.

## 6. SQLite

`SqliteStore` in both libraries creates these tables:

```sql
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
```

- `value` and `entry` hold canonical text (section 1 of
  [record-format.md](record-format.md)).
- Versions come from one counter for the whole database, the `version` row
  of `leash_meta`, which is raised on every `put`.
- Every write runs in a `BEGIN IMMEDIATE` transaction. A file on disk is
  opened in WAL mode, with a busy timeout of 5 seconds unless set otherwise.

Several threads and several processes on one machine, in either language,
can share one file. SQLite's locking does not work reliably on network file
systems; for several machines, use a store on a database server (section 7).

## 7. PostgreSQL

`PostgresStore` in both libraries works on these tables. Its `setup` creates
them, and the same text is exported as `POSTGRES_SCHEMA` for a product that
creates its tables in migrations.

```sql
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
```

- `value` and `entry` hold canonical text (section 1 of
  [record-format.md](record-format.md)), as in SQLite. They are `text` and
  not `jsonb`: `jsonb` cannot hold every string JSON can, and does not keep
  the text as it was written.
- Keys and chain names are compared byte by byte (`COLLATE "C"`), whatever
  the collation of the database. The database's encoding must be UTF8, so
  that the order of the bytes is the order of the code points.
- Versions come from the sequence `leash_version`: one counter for the whole
  database. A version that was drawn and not used is skipped. The sequence
  must never be set back: a version would repeat.
- PostgreSQL's `text` cannot hold the character U+0000. Keys and chain names
  never contain it (section 2). In a value it is written as the six
  characters `\u0000`, as canonical text writes every control character.
- The `schema` row of `leash_meta` is the number of this layout, 1. `setup`
  refuses tables with another number.
- Every operation is one statement, so it is complete or absent whatever the
  connection's transaction settings are:
  - `put` with expected version 0 is an `INSERT ... ON CONFLICT (key) DO
    NOTHING`. Any other `put` is an `UPDATE ... WHERE key = $1 AND version
    = $3`. `delete` is a `DELETE` with the same condition. Each succeeded
    when it changed one row.
  - `append` is one `INSERT` that selects its row only when the position is
    one more than the chain's last. The primary key settles two entries
    offered for the same position.
- At the isolation levels "repeatable read" and "serializable" the database
  can cancel a write that lost to another (SQLSTATE 40001). The store
  answers that the write did not happen. Any other error is let through.

Any number of servers, in either language, can share one database. They must
connect to the primary: a write has to be visible to the next read.

## 8. Writing your own store

A table for items with a version column and a table for entries with a
primary key on `(chain, seq)` is all it takes. In SQL, `put` is

```sql
UPDATE items SET value = ?, version = <next> WHERE key = ? AND version = ?
```

(or an `INSERT` that fails on the primary key, for expected version 0), and
`append` is an `INSERT` that fails on the primary key, after checking that
the position before it is the last. Take versions from a sequence or from
one counter for the whole table, not from `version + 1`: a key that is
deleted and written again must not get a version it had before. Run the
store check from section 1 against your store before you rely on it.

Keep the record table where ordinary application code cannot update or
delete rows: the hash chain shows tampering, and database permissions make it
harder to attempt.
