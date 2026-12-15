# Stores

The kit keeps four things: grants, approval requests, the running totals of
limits, and the record. It keeps them in a **store**. This page describes
the three stores that come with the kit and how to write one on another
database.

The exact layout of what is stored is in
[spec/storage.md](../spec/storage.md).

## The stores that come with the kit

| Store | Where the data is | Use it for |
| --- | --- | --- |
| `PostgresStore` | A PostgreSQL database | A product that runs on more than one server |
| `SqliteStore` | One file | A product that runs on one machine |
| `MemoryStore` | Memory | Tests, and trying the kit out |

### PostgresStore

A PostgreSQL database that any number of servers share.

> Newer than version 0.1.1: until the next release it is only in the
> repository. Build from a checkout to use it.

```ts
import pg from 'pg';
import { PostgresStore } from 'leash-kit/postgres';

const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL });
const store = new PostgresStore(pool);
await store.setup(); // creates the tables if they are not there yet
```

```python
import os

from psycopg_pool import ConnectionPool
from leash_kit import PostgresStore

pool = ConnectionPool(os.environ["DATABASE_URL"], kwargs={"autocommit": True}, open=True)
store = PostgresStore(pool)
store.setup()  # creates the tables if they are not there yet
```

- **The kit does not bring a database driver.** You give the store a
  connection pool, and the pool stays yours: the store never closes it.
  - TypeScript: a `Pool` from the [`pg`](https://www.npmjs.com/package/pg)
    package (`npm install pg`). Anything else with the same
    `query(text, values)` method will do.
  - Python: a `ConnectionPool` from
    [psycopg 3](https://www.psycopg.org/psycopg3/docs/)
    (`pip install "leash-kit[postgres]"`). Not the async pool: the kit's
    async functions do their work on the store in worker threads.
- **Any number of servers, in either language, can share the database.**
  The tests run Node processes and Python processes against one database at
  the same time, and check that together they hold one limit and write one
  record.
- **`setup()` creates three tables and a sequence** in the schema that the
  connections' `search_path` names, if they are not there yet. It is safe to
  call on every start, and from many servers at the same moment. If you
  create tables in migrations, apply `POSTGRES_SCHEMA` there (it is exported
  next to the store) and never call `setup()`.
- **Connect to the primary.** A read replica lags behind, and the off switch
  must be seen by the agent's very next call.
- **It needs PostgreSQL 15 or newer, and a database with the encoding
  UTF8.** `setup()` refuses any other encoding. It is tested on PostgreSQL
  15, 16, 17, 18 and 19.
- **Every operation is one statement.** The store opens no transactions and
  keeps nothing on a connection. The default isolation level, read
  committed, is the right one. At "repeatable read" and "serializable" the
  store works too: there the database sometimes cancels a write that lost
  to another, the store answers "not written", and the kit tries again as
  it does after any lost race.
- **In Python, create the pool with `autocommit`.** Without it, psycopg
  wraps each statement in a transaction of its own, which works and costs
  two more trips to the database every time.
- **What a call costs.** A call that is allowed and counts towards a limit
  sends 5 statements, and 2 more when it completes. A call that a rule
  refuses sends 3. With the database on the same machine that came to about
  2 milliseconds for an allowed call in our measurements; add your network's
  round trips.
- **Many calls at the same instant for one grant.** Calls for a grant with
  limits are counted one after another, on every store. Up to about a
  hundred that arrive at the very same moment are all decided. Beyond that,
  the rest fail with the error `conflict`, which is safe to try again.
  Grants without limits do not have this ceiling.
- **Back it up and move it with the rest of your data.** The tables are
  ordinary tables. One thing to watch if you move the database by logical
  replication: it has not always copied sequences. Make sure `leash_version`
  on the new database stands above its last value on the old one. A version
  must never repeat.

We have not run it behind a connection pooler such as PgBouncer. Nothing in
it should need more than a pooler in transaction mode gives, because every
operation is one statement, but that is reasoning, not a test.

**Give the application's role only what it needs.** The role that runs
`setup()`, or your migrations, owns the tables. The role your servers
connect with can do with less:

```sql
GRANT USAGE ON SCHEMA public TO leash_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON leash_items TO leash_app;
GRANT SELECT, INSERT ON leash_record TO leash_app;
GRANT USAGE ON SEQUENCE leash_version TO leash_app;
```

With exactly these, the servers can add to the record and read it, and
cannot change or remove an entry in it. The tests run the kit as such a
role. A role like this cannot run `setup()`: create the tables with the
role that owns them.

### SqliteStore

One SQLite file.

```ts
import { SqliteStore } from 'leash-kit/sqlite';

const store = new SqliteStore('leash.db');                           // or ':memory:'
const patient = new SqliteStore('leash.db', { busyTimeoutMs: 10_000 });
```

```python
from leash_kit import SqliteStore

store = SqliteStore("leash.db")
patient = SqliteStore("leash.db", busy_timeout_ms=10_000)
```

- It uses the SQLite that ships with Node (22.13 or newer) and with Python.
  Nothing else to install. Node 22 prints a warning, once, that its SQLite
  module is experimental; Node 24 does not.
- **Any number of threads and processes on one machine** can share the file,
  in either language. A Node server and a Python worker can use the same
  file at once; the tests do exactly that.
- A writer that finds the file busy waits up to five seconds
  (`busyTimeoutMs`, `busy_timeout_ms`) before it gives up.
- **It is not for several machines.** SQLite's locking is not reliable on
  network file systems. Two servers need `PostgresStore`, or a store on
  another database server.
- The file is opened in WAL mode, so it comes with two more files next to
  it (`leash.db-wal`, `leash.db-shm`). Back up with SQLite's own backup
  command, not by copying the one file while the server runs.

### MemoryStore

```ts
import { MemoryStore } from 'leash-kit';
```

```python
from leash_kit import MemoryStore
```

Everything is gone when the process ends. For tests, demos and trying the
kit out.

## What a store must do

A store is eight operations over two kinds of thing.

**Items** are values under keys. Each item has a version that changes on
every write.

| Operation | What it does |
| --- | --- |
| `get(key)` | The item: its key, value and version. Nothing if there is none. |
| `put(key, value, expectedVersion)` | Writes the value **if the item's version is still the expected one**. 0 means "the key must not exist yet". Answers whether it wrote. |
| `delete(key, expectedVersion)` | Removes the item if its version is still the expected one. Answers whether it did. |
| `list(prefix)` | Every item whose key starts with the prefix. |

**The record** is, for each customer account (a "chain"), entries at
positions 1, 2, 3 and so on.

| Operation | What it does |
| --- | --- |
| `append(chain, seq, entry)` | Adds the entry **if `seq` is the next free position**. Answers whether it did. |
| `head(chain)` | The last entry. |
| `read(chain, fromSeq, limit)` | Entries in order, from a position. |
| `chains()` | The names of the chains that have entries. |

The signatures are in
[typescript/src/store.ts](../typescript/src/store.ts) and
[python/src/leash_kit/store.py](../python/src/leash_kit/store.py). In
TypeScript the operations return promises. In Python they are plain methods,
and several threads will call them at once.

Everything the kit promises under load comes from two guarantees:

1. **Of several `put`s that expect the same version, exactly one writes.**
   This is what keeps a limit from being overshot by calls that arrive
   together, and lets an approval be used once.
2. **Of several `append`s for the same position, exactly one is accepted,
   and never at a position other than the next.** This is what keeps the
   record a chain.

And three rules that are easy to miss:

- **A key never gets the same version twice**, also not after it was deleted
  and written again. Take versions from a sequence or one counter. Do not
  compute `version + 1`.
- **A write is visible to every reader as soon as it has succeeded.** The
  off switch works by writing the grant. The agent's next call, on whatever
  server it lands, must read it as revoked. A read replica that lags behind
  breaks this: read from the primary.
- **Values come back equal to what was written**, and keys are told apart by
  case. Some databases compare text without regard to case by default.

## Checking your store

The kit ships a check that exercises every rule above, including the races:

```ts
import { checkStore } from 'leash-kit/testing';

await checkStore(() => new MyStore(testDatabase)); // must return a fresh, empty store each time
```

```python
from leash_kit.testing import check_store

check_store(lambda: MyStore(test_database))
```

It fails with the first rule that does not hold, in words:

```
put must refuse a key that does not exist when a version above 0 is expected
```

Run it in your own test suite, against the real database, before you rely
on the store. It is what the kit's own stores are tested with.

## A store on another database

`PostgresStore` is the worked example. Each library's version is one short
file:
[typescript/src/stores/postgres.ts](../typescript/src/stores/postgres.ts)
and
[python/src/leash_kit/postgres.py](../python/src/leash_kit/postgres.py).
Its tables are in section 7 of [spec/storage.md](../spec/storage.md), and
these are its statements:

| Operation | Statement | Succeeded when |
| --- | --- | --- |
| `get` | `SELECT key, value, version FROM leash_items WHERE key = $1` | |
| `put`, expected version 0 | `INSERT INTO leash_items (key, value, version) VALUES ($1, $2, nextval('leash_version')) ON CONFLICT (key) DO NOTHING` | one row was inserted |
| `put`, otherwise | `UPDATE leash_items SET value = $2, version = nextval('leash_version') WHERE key = $1 AND version = $3` | one row was updated |
| `delete` | `DELETE FROM leash_items WHERE key = $1 AND version = $2` | one row was deleted |
| `list` | `SELECT key, value, version FROM leash_items WHERE key >= $1 AND key < $2`, where `$2` is the prefix with its last character raised by one | |
| `append` | `INSERT INTO leash_record (chain, seq, entry) SELECT $1, $2, $3 WHERE $2 = 1 + COALESCE((SELECT MAX(seq) FROM leash_record WHERE chain = $1), 0) ON CONFLICT (chain, seq) DO NOTHING` | one row was inserted |
| `head` | `SELECT entry FROM leash_record WHERE chain = $1 ORDER BY seq DESC LIMIT 1` | |
| `read` | `SELECT entry FROM leash_record WHERE chain = $1 AND seq >= $2 ORDER BY seq LIMIT $3` | |
| `chains` | `SELECT DISTINCT chain FROM leash_record`, written so that it steps through the index | |

Things to get right, on any database:

- **Keep values as text, not as `jsonb`.** Write the JSON text and parse it
  when reading. A `jsonb` column refuses some strings an agent can send
  (those that hold the character U+0000), and a call whose entry cannot be
  written is refused.
- **Compare keys byte by byte.** A database's own collation may count
  capital and small letters as the same, or sort by the rules of a
  language. Then two different keys can count as one, and a search by
  prefix cannot use the index. In PostgreSQL the columns are `COLLATE "C"`.
- **Do not search a prefix with `LIKE`.** Keys hold `%` and `_`, which
  `LIKE` reads as wildcards.
- **A version is a number in the store's answers.** Some database drivers
  hand back 64-bit numbers as text.
- **`put` and `append` must not be retried blindly.** If the connection
  drops after the statement was sent, you do not know whether it was
  applied. Let the error through. The kit treats a failed check as "not
  allowed".
- **Keep the record table out of reach of ordinary application code.** Give
  the role your application uses `INSERT` and `SELECT` on it, and not
  `UPDATE` or `DELETE`. The hash chain shows tampering; database permissions
  make it harder to attempt.
- **Read from the primary.**

`checkStore` tells you whether your store holds. Stores for more databases
are the most useful thing to contribute: see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## Sharing one store between the two libraries

The TypeScript and the Python library store exactly the same keys and
values. A product with a Node server and a Python worker can point both at
one store: a grant given through one is enforced by the other, an approval
requested through one can be decided and used through the other, and both
write to one record.

One caution, for whole numbers beyond 2^53 - 1 that a JSON number cannot
hold exactly: the two languages read them differently. The Python library
refuses a call that holds one; the TypeScript library is handed a rounded
number and judges that. See
[rules-and-limits.md](rules-and-limits.md#very-large-whole-numbers).
