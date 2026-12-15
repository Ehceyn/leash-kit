# Contributing

Thank you for helping. This kit decides whether an agent may act, so being
right matters more than being clever. Small, well-explained changes are the
most welcome kind.

## The three most useful contributions

### 1. A store for another database

The kit ships stores for PostgreSQL, for SQLite and for memory. A product
that keeps its data in MySQL, SQL Server, DynamoDB or another database
needs one more.

[docs/stores.md](docs/stores.md) says what a store must do, and the
PostgreSQL store shows one way to do it. A store is accepted when it passes
the check that ships with the kit (`checkStore` in TypeScript, `check_store`
in Python) against the real database, in a test that others can run.

### 2. A correction to the login provider table

[docs/login-providers.md](docs/login-providers.md) lists what each login
provider puts in its access tokens. Providers change. If a line is wrong or
missing, open a pull request that changes it and **links to the provider's
own documentation** for the claim. A token you decoded yourself is good
evidence too: say how it was issued, and remove anything that identifies you.

### 3. A case where the two libraries disagree

The TypeScript and the Python library must give the same answer for the same
call, down to the stored bytes. If you find a call, a grant or a record for
which they do not, that is a bug even if neither answer looks wrong. Open an
issue with the input, or add it to the test vectors (below).

## Changing the code

**TypeScript** (Node 22.13 or newer), in `typescript/`:

```
npm install
npm run typecheck
npm test
npm run build
```

**Python** (3.10 or newer), in `python/`:

```
pip install -e ".[dev]"
pytest
```

Some Python tests run the two libraries against one database. They need
Node and a built TypeScript library (`npm run build`), and are skipped
without them. Set `LEASH_KIT_REQUIRE_NODE=1` to make that an error instead.

**The tests of the PostgreSQL store** need a PostgreSQL server, 15 or
newer. Give its address to either test suite:

```
LEASH_KIT_POSTGRES_URL=postgres://postgres:password@127.0.0.1:5432/postgres npm test
LEASH_KIT_POSTGRES_URL=postgres://postgres:password@127.0.0.1:5432/postgres pytest
```

The role must be allowed to create schemas and roles. Every test works in a
schema of its own, named `leash_test_` and some random letters, and drops it
afterwards; nothing else in the database is touched. Use a server you keep
for tests all the same. Without the variable these tests are skipped. Set
`LEASH_KIT_REQUIRE_POSTGRES=1` to make that an error instead.

**The examples**, after building the TypeScript library and running
`npm install` in `examples/typescript/`:

```
PYTHON=python node examples/check.mjs
```

### Where things are

Both libraries have the same parts under the same names
(`typescript/src/*.ts`, `python/src/leash_kit/*.py`).

| Part | What it does |
| --- | --- |
| `policy` | The rules: checking them as written, and deciding what they say about a call. Pure: no store, no clock. |
| `limits` | The limits: what a call costs, and the running totals. Pure. |
| `canonical` | JSON values, their one canonical text, hashes, and exact decimals. |
| `record` | The record: writing entries, reading them, checking them. |
| `leash` | The guard: the order of the checks for one call. |
| `grants`, `approvals` | Grants and approval requests. |
| `identity` | Reading the caller from token claims. |
| `mcp`, `http` | The adapters. |
| `store`, and `stores/` (TypeScript) or `sqlite` and `postgres` (Python) | The store interface, and the stores that ship. |
| `testing` | The check for stores. |
| `cli` | `leash-kit verify`. |

### The format and the test vectors

[spec/](spec/README.md) is the definition of what the two libraries do: the
record, the rules and limits, and what is stored. `spec/vectors/` holds
cases with their expected answers.

- The TypeScript library writes the vectors (`npm run vectors`), and a test
  fails when they are out of date. The Python library must reproduce every
  one.
- A change that alters a vector changes the format. Say so in the pull
  request, change the spec in the same pull request, and change both
  libraries.
- A new case is added in `typescript/test/make-vectors.ts`.

### Principles the code holds to

**Never a silent yes.** If something cannot be checked, the answer is no: a
store that is down, a stored value that is not what the kit wrote, an
argument that is missing or of the wrong kind. When in doubt between
refusing too much and allowing too much, refuse.

**No record, no action.** The entry that says a call was let through is
written before the call is. A change must not open a path on which an action
runs and the record is silent.

**The two libraries answer the same.** A change to one is a change to both,
with a vector or a test in each that pins it.

**Say what was not done.** What an agent or a person is told names the rule,
the limit or the request, and says plainly that nothing was carried out.
Errors from inside (the store, the product's own functions) are never passed
on to an agent.

### The decision logic

`policy`, `limits` and the order of the checks in `leash` decide what an
agent may do. A mistake there lets something through that a customer
forbade.

- Every change to them comes with a test that fails without it.
- They stay free of input and output, so that they can be read in one
  sitting.
- A change to what a rule or a limit means is a change to the format.

### The documentation

Every call the guide and the READMEs show is made by
[examples/typescript/guide-check.ts](examples/typescript/guide-check.ts) and
[examples/python/guide_check.py](examples/python/guide_check.py). If you
document a new option, add it there. The output quoted in the documentation
comes from the examples; `examples/check.mjs` fails when the examples no
longer print it.

## Reporting a security problem

Please do not open a public issue. See [SECURITY.md](SECURITY.md).

## Licence

By contributing you agree that your contribution is licensed under the
Apache License 2.0, as the rest of the project is.
