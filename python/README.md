# leash-kit for Python

A library you add to your product so that your customers can let AI agents
work inside it, with limits: a grant that says what an agent may do, a
person to ask before risky actions, a record of every action that shows if
it was edited, and an off switch.

It runs inside your own server. It makes no network connection of its own
and has no dependencies. A TypeScript library with the same behaviour can
share its database.

This page is the reference for the package. The repository has the
[overview](https://github.com/Ehceyn/leash-kit#readme), the
[guide](https://github.com/Ehceyn/leash-kit/blob/main/docs/guide.md) and
[examples](https://github.com/Ehceyn/leash-kit/blob/main/examples/README.md).

## Install

```
pip install leash-kit
pip install "leash-kit[mcp]"         # with the MCP SDK, for leash_kit.mcp
pip install "leash-kit[postgres]"    # with psycopg 3, for PostgresStore
```

Python 3.10 or newer. The package is typed.

## In an MCP server

```python
from leash_kit import Leash, SqliteStore
from leash_kit.mcp import guard

leash = Leash(SqliteStore("leash.db"))

@server.tool()
@guard(leash, "payments.create")
def pay_supplier(supplier: str, amount: float) -> str:
    ...  # your function, as it was

leash.grants.create(
    agent_id="books-assistant",
    user_id="ada",
    rules=[
        {"action": "payments.create", "effect": "allow"},
        {"action": "payments.create", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
    ],
    limits=[{"action": "payments.create", "max": 3000, "per": "day", "sum": "amount"}],
)
```

`guard` works with the official SDK, `mcp` version 2 (`MCPServer`), on plain
and on `async def` tools. It goes under `@server.tool()`.

## Anywhere else

```python
from leash_kit import Principal

result = leash.run(Principal("books-assistant", "ada"), "payments.create", input, lambda: payments.create(input))
# result.status is "done" (result.value), "denied" (result.code, result.message) or "pending" (result.approval)
```

In async code:

```python
result = await leash.run_async(who, "payments.create", input, pay)   # pay may be an async function
```

## What the package holds

### `leash_kit`

**`Leash(store, ...)`**

| Option | Meaning |
| --- | --- |
| `store` | Where everything is kept. Required. |
| `record_key` | A secret that signs every entry of the record. At least 16 bytes. |
| `approval_ttl_seconds` | How long a request stays open and an approval stays usable. Default one day. |
| `notify(approval)` | Called when a new request waits for a person. A plain function. |
| `on_record(entry)` | Called with every entry after it is written. |
| `on_error(error, context)` | Called with problems that must not stop a call in progress. Default: the `leash_kit` logger. |
| `max_stored_input_bytes` | Inputs larger than this are left out of the record; their fingerprint is kept. Default 32768. |
| `approval_poll_ms` | How often a call that waits for approval looks again. Default 1000. |
| `now`, `ids` | A clock and an id maker, for tests. |

**The guard**

| Call | What it does |
| --- | --- |
| `leash.define_action(name, title=, args=, describe=, redact=)` | Tells the kit about one of your actions. Optional. |
| `leash.run(principal, action, input, handler, outcome=, wait_for_approval_ms=)` | Checks a call and, if it is allowed, runs the handler and records how it ended. The handler takes no arguments. |
| `leash.authorize(principal, action, input, wait_for_approval_ms=)` | Checks a call. On `Allowed`, call one of `complete()`, `fail(error)` or `release()` on the answer. |
| `leash.run_async(...)`, `leash.authorize_async(...)` | The same from async code. An `Allowed` answer also has `complete_async()`, `fail_async(error)` and `release_async()`. |

The answers are `Done`, `Allowed`, `Denied` and `Pending`; each has a
`status`. A refusal carries one of these codes: `no_grant`, `grant_revoked`,
`grant_suspended`, `grant_expired`, `rule_denied`, `not_allowed`,
`limit_exceeded`, `approval_rejected`, `invalid_input`.

`run` and `authorize` raise when the check itself could not be completed,
for example when the store is down. That is never "allowed".

**`leash.grants`**

| Call | What it does |
| --- | --- |
| `create(agent_id=, user_id=, rules=, tenant_id=, label=, limits=, expires_at=, by=, allow_unknown_actions=)` | Gives an agent a grant. Fails with `grant_exists` if it holds a live one for that person. |
| `get(id)`, `find(principal)`, `list(tenant_id=, agent_id=, user_id=, status=)` | Reads grants. |
| `update(id, by=, rules=, limits=, label=, expires_at=)` | Changes a grant. A field left out stays as it is (`KEEP`); `None` removes a label or an expiry. What was used of the limits is kept. |
| `suspend(id, by=, reason=)`, `resume(id, by=, reason=)` | Pauses a grant, and lets it work again. |
| `revoke(id, by=, reason=)` | The off switch, for good. |
| `revoke_agent(agent_id, by=, reason=, tenant_id=)` | Revokes every grant an agent holds. |
| `usage(id)` | How much of each limit is used in the current period. |

**`leash.approvals`**

| Call | What it does |
| --- | --- |
| `list(tenant_id=, grant_id=, status=)`, `get(id)` | Reads requests, oldest first. |
| `approve(id, by=, note=)` | Says yes. The agent's next identical call is carried out, once. |
| `reject(id, by=, note=)` | Says no. |

**`leash.record`**

| Call | What it does |
| --- | --- |
| `read(...)`, `entries(...)` | Entries, oldest first, as dicts: a list, or an iterator for long records. Filters: `tenant_id`, `agent_id`, `grant_id`, `types`, `since`, `until`, `from_seq`, `limit`. |
| `export(tenant_id=)` | The record as text, one entry per line. |
| `verify(tenant_id=, expect=)` | Checks the record as stored. |
| `checkpoint(tenant_id=)` | The last entry's position and hash. |
| `tenants()` | The accounts that have a record. |

**Functions and classes**

| | |
| --- | --- |
| `verify_entries(entries, key=, expect=, after=)`, `Verifier` | Check a list of entries, or a long list one entry at a time. |
| `principal_from_claims(claims, tenant_claim=, agent_claim=, user_claim=)` | Reads the caller from the claims of a validated token. |
| `http_answer_for(decision, approval_url=)` | The HTTP response for a call that was refused or waits for approval. |
| `check_rules`, `check_limits`, `evaluate_rules`, `describe_limit` | The rules and limits on their own, for a settings page that wants to check or explain a grant before saving it. |
| `canonicalize`, `to_json`, `call_digest`, `GENESIS` | The pieces of the record format. |
| `SqliteStore(path, busy_timeout_ms=)`, `SQLITE_SCHEMA` | A store in one SQLite file. |
| `PostgresStore(pool)`, `POSTGRES_SCHEMA` | A store in a PostgreSQL database, for a product that runs on more than one server. `pool` is a `ConnectionPool` from psycopg 3: `pip install "leash-kit[postgres]"`. `store.setup()` creates the tables. New in version 0.2.0. See [docs/stores.md](https://github.com/Ehceyn/leash-kit/blob/main/docs/stores.md). |
| `MemoryStore` | A store for tests and demos. |
| `Store`, `StoredItem` | What a store of your own must provide. |
| `LeashError` | What the kit raises about grants, requests, callers and the store. `code` is one of `invalid_request`, `invalid_grant`, `grant_exists`, `not_found`, `wrong_state`, `identity`, `conflict`, `store`. A `TypeError` means the kit was called in a way it cannot be, such as `run` with an async handler. |

### `leash_kit.mcp`

| | |
| --- | --- |
| `guard(leash, action, identify=, input=, wait_for_approval_ms=, approval_url=, tenant_claim=, agent_claim=, user_claim=)` | Puts an MCP tool's function behind the guard. |
| `principal_from_access_token(token, ...)` | Reads the caller from the SDK's `AccessToken`. |
| `tool_result_for(decision, approval_url=)` | The MCP tool result for a call that was refused or waits for approval. |

### `leash_kit.testing`

`check_store(lambda: MyStore())`: checks that a store of your own keeps every
rule the kit relies on.

### The command line

```
leash-kit verify record.jsonl [--expect <seq>:<hash>] [--key-env NAME] [--key-hex-env NAME] [--json]
python -m leash_kit verify record.jsonl
```

Checks an exported record. Exit code 0: intact. 1: not intact. 2: the check
could not be run.

## Things to know

- **The plain calls block.** `run`, `authorize` and everything on `grants`,
  `approvals` and `record` do their work on the calling thread, and are safe
  to call from many threads. In async code use `run_async` and
  `authorize_async`: the kit's work on the store then runs in a worker
  thread, so the event loop is never held up by the database. Reading the
  call's arguments (turning them into JSON and fingerprinting them) is done
  on the loop and takes time in proportion to their size. To call the other
  functions from async code, hand them to a thread yourself
  (`asyncio.to_thread`).
- **Event loops.** The async calls work on asyncio, and on any loop anyio
  supports (such as trio) when anyio is installed.
- **Waiting for approval.** With `wait_for_approval_ms`, a plain call holds
  its thread while it waits, and wakes at once when the decision is made in
  the same process. An async call holds no thread and looks again every
  `approval_poll_ms`. Both give the same answer.
- **Cancelling.** If an async caller is cancelled after its call was let
  through but before the handler ran, what the call used is given back. If
  it is cancelled while the handler runs, the action is recorded as failed:
  whether it took effect is not known. A coroutine that is thrown away
  without being cancelled (its event loop was closed under it) is like a
  process that died at that moment: what the call used is not given back.
- **`notify` is a plain function**, not an async one. The agent's call waits
  for it, so start slow work and return.
- **`args`, `describe` and `redact` may be async** only for calls that come
  in through `run_async` or `authorize_async`. `redact` and `describe` are
  handed copies. If `args` or `redact` raises, the call is refused; the
  agent is told only that the function failed, and the error goes to
  `on_error`.
- **Guarding a tool does not define its action.** The check for misspelt
  actions in grants starts when you call `define_action`. Define all your
  actions, or none.
- **Values are JSON.** Tuples become lists; dataclasses become objects;
  dates, times and UUIDs become text. A `set`, `bytes` or an object of your
  own is refused: the call is denied as `invalid_input`. Dates are written
  as Python writes them (`isoformat`), which is not byte for byte what
  JavaScript writes for the same moment.
- **Pydantic models** are read in pydantic's own JSON form. In that form a
  `Decimal` is text, so no rule can compare it: give the rules a number
  with `args`, or pass the amount outside the model.
- **Whole numbers beyond 2^53 - 1, and `Decimal`.** Python holds them
  exactly. The kit takes one when the number JSON writes for it reads back
  as exactly that value: 2^53, 10^18 and `Decimal("199.99")` do. 2^53 + 1,
  2^60 and a `Decimal` with thirty digits do not, and a call that holds one
  is refused as `invalid_input` (`NotJsonNumber`, a `TypeError`, from
  `to_json`). The kit will not record, fingerprint or judge a number that is
  not the one your handler would act on. Send ids as text, or hand the kit
  the id as text with the guard's `input` option.

## Licence

Apache-2.0.
