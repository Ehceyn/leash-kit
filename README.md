<picture>
  <source media="(prefers-color-scheme: dark)" srcset="brand/banner-dark.svg">
  <img src="brand/banner-light.svg" width="100%" alt="leash-kit. Limits, approvals, a record and an off switch for AI agents.">
</picture>

# leash-kit

leash-kit is a library a software company adds to its product so that its
customers can let AI agents work inside it, with limits.

It gives every agent four things:

1. **A grant with limits.** "May read invoices, may pay suppliers up to
   3,000 a day, may never delete anything."
2. **A person to ask first.** Risky actions wait until a person approves
   that exact action.
3. **A record.** Every action is written down as "agent X, acting for person
   Y", in a form that shows if it was edited afterwards.
4. **An off switch.** One call stops one agent. The person's own account is
   untouched.

It is not a login system. Your login system says who is calling; leash-kit
decides what that caller may do, action by action, and keeps the record. It
works with whichever login system you already have.

It runs entirely inside your own systems. There is no service to sign up for
and nothing leaves your servers. There are two libraries, for TypeScript and
for Python, that behave the same and can share one database.

> **Version 0.2.0.** On [npm](https://www.npmjs.com/package/leash-kit) and
> on [PyPI](https://pypi.org/project/leash-kit/) as `leash-kit`: see
> [Install](#install).

## What it looks like

A bookkeeping product lets Ada's assistant into her books. This is the output
of [examples/typescript/walkthrough.ts](examples/typescript/walkthrough.ts);
the Python example prints the same. (Shortened.)

```
  Grant gr_... for agent "books-assistant", acting for "ada":
    rule 1: allow   invoices.read, transactions.categorise
    rule 2: allow   payments.create
    rule 3: approve payments.create when amount gt 500
    rule 4: deny    invoices.delete
    limit 1: at most 50 actions per day (UTC)
    limit 2: a total "amount" of at most 3000 per day (UTC) for actions matching "payments.create"

The agent goes to work.

  invoices.read {}
    -> done: 3 open invoices
  invoices.delete {"id":"INV-1042"}
    -> refused (rule_denied): Rule 4 of the grant refuses "invoices.delete". Note on the rule: Agents never delete invoices.
  payments.create {"amount":120,"supplier":"Hartmann GmbH"}
    -> done: paid 120 to Hartmann GmbH
  payments.create {"amount":1200,"supplier":"Nordwind Logistik"}
    -> waiting for a person (request ap_...)

Ada is asked, and says yes.

  Request ap_... from "books-assistant": Pay 1200 EUR to Nordwind Logistik
  approved by ada

The agent sends the same call again. The approval is good for one payment.

  payments.create {"amount":1200,"supplier":"Nordwind Logistik"}
    -> done: paid 1200 to Nordwind Logistik
  payments.create {"amount":1200,"supplier":"Nordwind Logistik"}
    -> waiting for a person (request ap_...)

One more payment would take the day over its cap of 3000. Nobody is asked to approve it.

  payments.create {"amount":1900,"supplier":"Hartmann GmbH"}
    -> refused (limit_exceeded): Limit 2 of the grant is reached: a total "amount" of at most 3000 per day (UTC) for actions matching "payments.create". Used so far: 1320. This call needs 1900.

Ada switches the agent off. Her own account is untouched.

  Grant gr_... is revoked.
  invoices.read {}
    -> refused (grant_revoked): The grant of agent "books-assistant" was revoked.
```

Everything above is on record: 15 entries. Run the walkthrough with a file
name (`node walkthrough.ts record.jsonl`) and it writes them to that file,
one per line. Anyone who is handed the file can check it:

```
$ leash-kit verify record.jsonl
record.jsonl: 15 entries (no tenant), positions 1 to 15.
INTACT. Every entry matches its hash and follows the entry before it.
Checkpoint: 15:528ce1b2bd8ef560dd0506db6b5b2a901de354ac82a90ca14b89b4b3e1c217f9
Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to
--expect later proves that nothing up to this point was changed or removed.
```

After someone changes the payment of 1200 into 12 in that file:

```
$ leash-kit verify record.jsonl
record.jsonl: 15 entries (no tenant), positions 1 to 15.
NOT INTACT.
  entry 9: the hash does not match the content: the entry was changed
```

## Adding it to an MCP server

If agents reach your product through an MCP server, each tool already has a
function that does the work. Put that function behind the guard and say which
action it is.

TypeScript, with the official SDK (`@modelcontextprotocol/server` 2, or
`@modelcontextprotocol/sdk` 1):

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
```

Python, with the official SDK (`mcp` 2):

```python
from leash_kit import Leash, SqliteStore
from leash_kit.mcp import guard

leash = Leash(SqliteStore("leash.db"))

@server.tool()
@guard(leash, "payments.create")
def pay_supplier(supplier: str, amount: float) -> str:
    ...  # your function, as it was
```

On every call the guard reads who is calling from the access token your
server already validated, asks the kit, and either runs your function or
tells the agent, in words it can act on, that nothing was done:

```
! Refused. Rule 4 of the grant refuses "invoices.delete". Note on the rule: Agents never delete invoices. The action was not carried out.

! Not carried out: this action needs a person's approval first. Rule 3 of the grant asks for a person's approval
  of "payments.create". Request ap_... is waiting for a decision until <time>. A person can decide it here:
  https://books.example/approvals/ap_... Once it is approved, call this tool again with exactly the same arguments.
```

[docs/guide.md](docs/guide.md) takes an existing MCP server through all four
parts in a day. [examples/](examples/README.md) has a complete server in each
language, with an agent and a person to try it with.

If agents come in through an ordinary HTTP API instead, the same guard goes
in front of your request handlers: see "An HTTP API" in the guide.

## The four parts

The samples are TypeScript. Python has the same calls with Python's naming:
`leash.grants.create(agent_id=..., user_id=..., rules=[...])`. Each package's
own README lists them all: [typescript/README.md](typescript/README.md),
[python/README.md](python/README.md).

### 1. Grants

A grant is one customer's permission for one agent to act for one person.

```ts
const grant = await leash.grants.create({
  agentId: 'books-assistant', // the agent: the client id its access tokens carry
  userId: 'ada',              // the person it acts for
  tenantId: 'acme',           // the customer account, if your product has them
  rules: [
    { action: 'invoices.read', effect: 'allow' },
    { action: 'payments.create', effect: 'allow' },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    { action: 'invoices.delete', effect: 'deny', note: 'Agents never delete invoices.' },
  ],
  limits: [
    { max: 100, per: 'day' },
    { action: 'payments.create', max: 3000, per: 'day', sum: 'amount' },
  ],
  expiresAt: '2027-06-30T00:00:00Z',
});
```

- **Nothing is allowed unless a rule allows it.** A rule that refuses beats
  one that asks for approval, which beats one that allows.
- **Leaving an argument out never helps the agent.** A rule that looks at
  `amount` and finds none still restricts the call, and a limit that adds up
  `amount` refuses a call without one.
- **Limits hold under load.** Twenty calls that arrive at the same moment
  against a limit of five let five through. Amounts are added exactly: 0.1
  and 0.2 make 0.3.

[docs/rules-and-limits.md](docs/rules-and-limits.md) describes everything a
rule and a limit can say.

### 2. Approvals

A call that a rule marks `approve` is not carried out. A request is opened
for a person, and the agent is told to come back.

```ts
const waiting = await leash.approvals.list({ tenantId: 'acme', status: 'pending' });
await leash.approvals.approve(waiting[0].id, { by: 'ada' });
// or: await leash.approvals.reject(id, { by: 'ada', note: 'Wrong supplier.' });
```

An approval belongs to one exact call: the action and every argument. It
can be used once, and only until it expires (a day, unless you set
otherwise). Changing the amount by a cent makes it a different call that
needs its own approval.

The kit has no screens. Showing requests to a person and taking their answer
is your product's part; `notify` tells you when a new request is waiting.

### 3. The record

Every grant, every decision by a person and every call by an agent, allowed
or refused, becomes an entry. (A call repeated while its request still waits
for a person adds nothing new.) Each entry carries the hash of the one before
it, so an entry cannot be changed, removed or inserted without breaking the
chain. If the record cannot be written, the action does not run.

```ts
const entries = await leash.record.read({ tenantId: 'acme', agentId: 'books-assistant' });
const check = await leash.record.verify({ tenantId: 'acme' });
for await (const line of leash.record.export({ tenantId: 'acme' })) file.write(line);
```

The exported file is one JSON entry per line. Its format is written down in
[spec/record-format.md](spec/record-format.md), so an auditor can check it
with `leash-kit verify`, or with a few dozen lines of their own, without
trusting the product that wrote it.

[docs/the-record.md](docs/the-record.md) explains checkpoints and signing
keys, and says exactly what a check does and does not prove.

### 4. The off switch

```ts
await leash.grants.revoke(grant.id, { by: 'ada', reason: 'No longer needed.' });   // one grant, for good
await leash.grants.suspend(grant.id, { by: 'ada' });                               // pause; resume() undoes it
await leash.grants.revokeAgent('books-assistant', { by: 'security@yourcompany' }); // every grant the agent holds
```

The agent's next call is refused, on every server. Revoking also cancels
the agent's open approval requests. Nothing about the person's own login
changes.

## Install

Node 22.13 or newer, or Python 3.10 or newer. Neither library needs any
other package. The MCP adapters use the MCP SDK you already have.

```
npm install leash-kit
pip install leash-kit            # pip install "leash-kit[mcp]" brings the MCP SDK too
```

If a registry does not have the newest version yet, its files are on the
[releases page](https://github.com/Ehceyn/leash-kit/releases).

Or build it from a checkout of this repository:

```
cd typescript && npm install && npm pack     # builds, and writes leash-kit-0.2.0.tgz
npm install /path/to/leash-kit-0.2.0.tgz     # in your own project

pip install /path/to/this/repository/python  # pip install "/path/to/this/repository/python[mcp]" brings the MCP SDK too
```

## Where it keeps its data

In a **store**. Three come with the kit:

- `PostgresStore`: a PostgreSQL database. For a product that runs on more
  than one server. You give it the connection pool you already have.
- `SqliteStore`: one SQLite file. Good for one machine, with any number of
  processes.
- `MemoryStore`: for tests and trying things out.

For another database, a store is eight small functions on top of it.
[docs/stores.md](docs/stores.md) describes all three, shows what a store
must do, and the kit ships a check that tells you whether yours does it.

## Your login system

The kit needs to know two things about a caller: which agent, and which
person it acts for. It reads them from the claims of an access token that
your login layer has already validated: the person from `sub`, the agent
from `act.sub`, `client_id` or `azp`. Where a provider names things
differently you say which claims to read.

[docs/login-providers.md](docs/login-providers.md) lists what Okta, Auth0,
Microsoft Entra, WorkOS, Stytch, Cognito, Keycloak and Cloudflare put in
their tokens, and the setting each needs.

## What it does not do

- **It does not log anyone in or validate tokens.** It trusts the identity
  your login layer hands it.
- **It only guards what you route through it.** A tool or an endpoint that
  agents can reach without the guard is not limited and not recorded.
- **It cannot tell a person from a program.** `by: 'ada'` is whatever your
  code passes. The calls that approve requests and change grants must only
  be reachable by people you have authenticated, never with an agent's
  token.
- **The off switch does not stop a call already let through.** It applies
  from the agent's next call.
- **Limits follow the UTC clock in fixed periods.** A daily limit starts
  again at 00:00 UTC. An agent can use a day's allowance just before
  midnight and another just after.
- **The record shows tampering; it cannot prevent it.** Someone who can
  write to your database can cut entries off the end, or rewrite the whole
  record, and leave a consistent chain behind. A checkpoint kept somewhere
  else catches both; see [docs/the-record.md](docs/the-record.md).
- **It does not know whether an action took effect.** If your function
  fails halfway, the record says the action was allowed and that it failed.
  What it used of the limits stays used.
- **It keeps what you give it.** Inputs go into the record and into
  approval requests. An action can say what to leave out, but see the note
  on fingerprints in [docs/the-record.md](docs/the-record.md) before relying
  on that for secrets.
- **It does not stop an agent from asking too often.** Refused calls, and
  calls that wait for a person, do not count towards limits. Put an ordinary
  rate limit in front of your server.
- **A grant with limits takes about a hundred calls at the same instant.**
  Calls for one grant that has limits are counted one after another. When
  more than about a hundred arrive at the very same moment, the rest fail
  with the error `conflict`, and nothing was carried out for them. They are
  safe to try again.
- **It has no screens.** Listing grants, deciding requests and switching
  agents off are function calls. The pages around them are yours.
- **It does not make an agent safe.** Within its grant an agent can still
  do the wrong thing. A grant is as good as its rules.

## What leaves your machine

Nothing. The libraries make no network connection and have no dependencies.
`leash-kit verify` reads one file and prints.

## How it is built

```
spec/         the format: record, rules and limits, storage, and test vectors
typescript/   the TypeScript library (Node 22.13+), 245 tests
python/       the Python library (3.10+), 414 tests
examples/     a walkthrough, a guarded MCP server and a guarded HTTP API, in both languages
docs/         the guide and the reference
```

The two libraries are held together by [spec/](spec/README.md): test vectors
that both must reproduce, down to the bytes of every stored value and every
hash. Further tests run a Node process and a Python process against one
SQLite file, and against one PostgreSQL database, each carrying on where the
other stopped, and compare what they leave behind. The MCP adapters are
tested against the real SDKs.

What decides a call is small and has no I/O: `policy` (the rules) and
`limits` in each library. Everything that must hold under load rests on one
guarantee of the store, a write that fails if the value changed since it was
read.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The most useful contributions are
stores for more databases, corrections to the login provider table, and
cases where the two libraries disagree.

## Security

Please report a vulnerability privately: see [SECURITY.md](SECURITY.md).
[docs/security-model.md](docs/security-model.md) says what the kit defends
against and what it leaves to you.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
