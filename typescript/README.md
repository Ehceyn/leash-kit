# leash-kit for TypeScript

A library you add to your product so that your customers can let AI agents
work inside it, with limits: a grant that says what an agent may do, a
person to ask before risky actions, a record of every action that shows if
it was edited, and an off switch.

It runs inside your own server. It makes no network connection and has no
dependencies. A Python library with the same behaviour can share its
database.

This page is the reference for the package. The repository has the
[overview](https://github.com/Ehceyn/leash-kit#readme), the
[guide](https://github.com/Ehceyn/leash-kit/blob/main/docs/guide.md) and
[examples](https://github.com/Ehceyn/leash-kit/blob/main/examples/README.md).

## Install

```
npm install leash-kit
```

Node 22.13 or newer. The package is ES modules only, with types included.

## In an MCP server

```ts
import { Leash } from 'leash-kit';
import { guardTool } from 'leash-kit/mcp';
import { SqliteStore } from 'leash-kit/sqlite';

const leash = new Leash({ store: new SqliteStore('leash.db') });

server.registerTool(
  'pay_supplier',
  { description: 'Pays a supplier.', inputSchema: z.object({ supplier: z.string(), amount: z.number() }) },
  guardTool(leash, 'payments.create', async ({ supplier, amount }) => {
    // your handler, as it was
  }),
);

await leash.grants.create({
  agentId: 'books-assistant',
  userId: 'ada',
  rules: [
    { action: 'payments.create', effect: 'allow' },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
  ],
  limits: [{ action: 'payments.create', max: 3000, per: 'day', sum: 'amount' }],
});
```

`guardTool` works with `@modelcontextprotocol/server` (version 2) and with
`@modelcontextprotocol/sdk` (version 1). It depends on neither.

## Anywhere else

```ts
const result = await leash.run(
  { principal: { agentId: 'books-assistant', userId: 'ada' }, action: 'payments.create', input },
  () => payments.create(input),
);
// { status: 'done', value }  |  { status: 'denied', code, message }  |  { status: 'pending', approval, message }
```

## What the package holds

### `leash-kit`

**`new Leash(options)`**

| Option | Meaning |
| --- | --- |
| `store` | Where everything is kept. Required. |
| `recordKey` | A secret that signs every entry of the record. At least 16 bytes. |
| `approvalTtlSeconds` | How long a request stays open and an approval stays usable. Default one day. |
| `notify(approval)` | Called when a new request waits for a person. |
| `onRecord(entry)` | Called with every entry after it is written. |
| `onError(error, context)` | Called with problems that must not stop a call in progress. Default: `console.error`. |
| `maxStoredInputBytes` | Inputs larger than this are left out of the record; their fingerprint is kept. Default 32768. |
| `approvalPollMs` | How often a call that waits for approval looks again. Default 1000. |
| `now`, `ids` | A clock and an id maker, for tests. |

**The guard**

| Call | What it does |
| --- | --- |
| `leash.defineAction(name, { title, args, describe, redact })` | Tells the kit about one of your actions. Optional. |
| `leash.run(request, handler, { outcome })` | Checks a call and, if it is allowed, runs the handler and records how it ended. |
| `leash.authorize(request)` | Checks a call. On `allowed`, call one of `complete()`, `fail(error)` or `release()` on the answer. |

A request is `{ principal, action, input, waitForApprovalMs, signal }`.
A refusal carries one of these codes: `no_grant`, `grant_revoked`,
`grant_suspended`, `grant_expired`, `rule_denied`, `not_allowed`,
`limit_exceeded`, `approval_rejected`, `invalid_input`.

`run` and `authorize` throw when the check itself could not be completed,
for example when the store is down. That is never "allowed".

**`leash.grants`**

| Call | What it does |
| --- | --- |
| `create(grant, { by, allowUnknownActions })` | Gives an agent a grant. Fails with `grant_exists` if it holds a live one for that person. |
| `get(id)`, `find(principal)`, `list({ tenantId, agentId, userId, status })` | Reads grants. |
| `update(id, { rules, limits, label, expiresAt }, { by })` | Changes a grant. What was used of the limits is kept. |
| `suspend(id, { by, reason })`, `resume(id, { by, reason })` | Pauses a grant, and lets it work again. |
| `revoke(id, { by, reason })` | The off switch, for good. |
| `revokeAgent(agentId, { by, reason, tenantId })` | Revokes every grant an agent holds. |
| `usage(id)` | How much of each limit is used in the current period. |

**`leash.approvals`**

| Call | What it does |
| --- | --- |
| `list({ tenantId, grantId, status })`, `get(id)` | Reads requests, oldest first. |
| `approve(id, { by, note })` | Says yes. The agent's next identical call is carried out, once. |
| `reject(id, { by, note })` | Says no. |

**`leash.record`**

| Call | What it does |
| --- | --- |
| `read(query)`, `entries(query)` | Entries, oldest first: a list, or an async iterator for long records. Filters: `tenantId`, `agentId`, `grantId`, `types`, `since`, `until`, `fromSeq`, `limit`. |
| `export({ tenantId })` | The record as text, one entry per line. |
| `verify({ tenantId, expect })` | Checks the record as stored. |
| `checkpoint({ tenantId })` | The last entry's position and hash. |
| `tenants()` | The accounts that have a record. |

**Functions**

| | |
| --- | --- |
| `verifyEntries(entries, { key, expect, after })`, `Verifier` | Check a list of entries, or a long list one entry at a time. |
| `principalFromClaims(claims, { tenantClaim, agentClaim, userClaim })` | Reads the caller from the claims of a validated token. |
| `httpAnswerFor(decision, { approvalUrl })` | The HTTP response for a call that was refused or waits for approval. |
| `checkRules`, `checkLimits`, `evaluateRules`, `describeLimit` | The rules and limits on their own, for a settings page that wants to check or explain a grant before saving it. |
| `canonicalize`, `toJson`, `callDigest`, `GENESIS` | The pieces of the record format. |
| `MemoryStore` | A store for tests and demos. |
| `LeashError` | What the kit raises about grants, requests, callers and the store. `code` is one of `invalid_request`, `invalid_grant`, `grant_exists`, `not_found`, `wrong_state`, `identity`, `conflict`, `store`. |
| `NotJsonError` | A `TypeError`: a value that cannot be read as JSON, such as a `bigint` that JSON does not hold exactly. |

### `leash-kit/mcp`

| | |
| --- | --- |
| `guardTool(leash, action, handler, options)` | Wraps the handler of an MCP tool. Options: `identify`, `waitForApprovalMs`, `approvalUrl`, `tenantClaim`, `agentClaim`, `userClaim`. |
| `principalFromAuthInfo(authInfo, options)` | Reads the caller from the SDK's `AuthInfo`. |
| `toolResultFor(decision, { approvalUrl })` | The MCP tool result for a call that was refused or waits for approval. |

### `leash-kit/sqlite`

`new SqliteStore(path, { busyTimeoutMs })`: a store in one SQLite file, using
the SQLite that ships with Node. `SQLITE_SCHEMA` is the tables it creates.

### `leash-kit/postgres`

`new PostgresStore(pool)`: a store in a PostgreSQL database, for a product
that runs on more than one server. `pool` is a `Pool` from the `pg` package,
which you install yourself, or anything else with the same `query` method.
`await store.setup()` creates the tables; `POSTGRES_SCHEMA` is those tables,
for your own migrations. Newer than version 0.1.1: until the next release it
is only in the repository. See
[docs/stores.md](https://github.com/Ehceyn/leash-kit/blob/main/docs/stores.md).

### `leash-kit/testing`

`checkStore(() => new MyStore())`: checks that a store of your own keeps
every rule the kit relies on.

### The command line

```
npx leash-kit verify record.jsonl [--expect <seq>:<hash>] [--key-env NAME] [--key-hex-env NAME] [--json]
```

Checks an exported record. Exit code 0: intact. 1: not intact. 2: the check
could not be run.

## Things to know

- **Values are JSON.** Inputs are read the way `JSON.stringify` would write
  them: a `Date` becomes text, `undefined` is dropped. A `bigint` is taken
  when the number JSON writes for it reads back as exactly that `bigint`
  (2^53 is, 2^53 + 1 is not). Any other is refused: the call is denied as
  `invalid_input`. Give it as text.
- **Whole numbers beyond 2^53 - 1** in a request have lost their last
  digits before your code or the kit sees them. That is how JavaScript reads
  JSON. Send ids as text.
- **`args`, `redact` and `describe` are your code.** `redact` and `describe`
  are handed copies. If `args` or `redact` throws, the call is refused; the
  agent is told only that the function failed, and the error goes to
  `onError`.
- **Guarding a tool does not define its action.** The check for misspelt
  actions in grants starts when you call `defineAction`. Define all your
  actions, or none.
- **`notify` may be async.** The agent's call waits for it.
- **`SqliteStore` on Node 22.** Node 22 prints a warning, once, that its
  SQLite module is experimental. Node 24 does not. The store works on both.
- **A wait for approval ends early** when the request's `signal` is aborted.
  With MCP, that is when the client cancels the call.

## Licence

Apache-2.0.
