# The guide: an existing MCP server, guarded, in a day

This takes a product that already has an MCP server and adds the four parts
to it: grants with limits, a person to ask first, the record, and the off
switch. If your agents come in through an ordinary HTTP API instead, read
steps 1 to 8 and then [An HTTP API](#an-http-api).

Every call shown here is run by
[examples/typescript/guide-check.ts](../examples/typescript/guide-check.ts)
and [examples/python/guide_check.py](../examples/python/guide_check.py), so
the guide cannot name something that does not exist.

## What you need before you start

- An MCP server whose tools do real work, in TypeScript (Node 22.13 or
  newer) or Python (3.10 or newer).
- **A login layer that already validates the access token of every call.**
  The kit does not log anyone in. It reads who is calling from the token your
  server has validated. If your server has no authentication yet, do that
  first: the MCP SDKs have bearer authentication built in, and the
  [examples](../examples/README.md) show the smallest working set-up.
- A place to keep data. One SQLite file is enough to start.

## 1. Name your actions

An **action** is one thing an agent can do in your product, by a name of
your choosing: `invoices.read`, `payments.create`, `invoices.delete`. Grants
are written in these names, so choose names a customer would understand.

- One action per tool is the usual choice. Two tools that do the same thing
  can share an action.
- Dots group actions. A rule for `payments.*` covers every name that starts
  with `payments.`.
- A name is 1 to 128 letters, digits and `_ . : / -`, and starts with a
  letter, a digit or `_`.

## 2. Make one Leash

One `Leash` object for the whole product, on a store.

```ts
import { Leash } from 'leash-kit';
import { SqliteStore } from 'leash-kit/sqlite';

export const leash = new Leash({ store: new SqliteStore('leash.db') });

leash.defineAction('invoices.read', { title: 'Read invoices' });
leash.defineAction('payments.create', { title: 'Pay a supplier' });
leash.defineAction('invoices.delete', { title: 'Delete an invoice' });
```

```python
from leash_kit import Leash, SqliteStore

leash = Leash(SqliteStore("leash.db"))

leash.define_action("invoices.read", title="Read invoices")
leash.define_action("payments.create", title="Pay a supplier")
leash.define_action("invoices.delete", title="Delete an invoice")
```

Defining your actions is optional and worth doing. Once any action is
defined, a grant with a rule that can match none of them is refused, so a
typing mistake such as `invoices.raed` is caught when the grant is made and
not when the agent is turned away. Define all of them or none: guarding a
tool does not define its action for you.

`SqliteStore` is right for one machine. For several machines there is
`PostgresStore`: see [stores.md](stores.md).

## 3. Put each tool behind the guard

Wrap the function each tool already has, and say which action it is.

```ts
import { guardTool } from 'leash-kit/mcp';

server.registerTool(
  'pay_supplier',
  { description: 'Pays a supplier.', inputSchema: z.object({ supplier: z.string(), amount: z.number().positive() }) },
  guardTool(leash, 'payments.create', async ({ supplier, amount }) => {
    // your handler, as it was
  }),
);
```

```python
from leash_kit.mcp import guard

@server.tool()
@guard(leash, "payments.create")
def pay_supplier(supplier: str, amount: float) -> str:
    ...  # your function, as it was
```

In Python, `@guard` goes **under** `@server.tool()`. It works on plain and on
`async def` functions.

From now on every call to the tool is checked first. Until you give a grant
(step 5), every call is refused: nothing is allowed unless a rule allows it.

### Who is calling

The guard needs two names for every call: the **agent**, and the **person**
it acts for. It reads both from the access token your server validated.

| | The agent | The person |
| --- | --- | --- |
| TypeScript | `authInfo.clientId` | `sub` in `authInfo.extra` |
| Python | `client_id` of the `AccessToken` | `subject` of the `AccessToken` |

In TypeScript your token verifier must put the token's `sub` into `extra`:

```ts
return { token, clientId: claims.client_id, scopes, expiresAt: claims.exp, extra: { sub: claims.sub } };
```

If the token names an actor (`act.sub`, RFC 8693), that actor is the agent.
A token issued to an application acting for itself, where the person and the
agent are the same, is refused: a grant is always for an agent acting for a
person.

If your product has customer accounts (organisations, workspaces), say which
claim holds the account. Each account then has its own grants and its own
record:

```ts
guardTool(leash, 'payments.create', handler, { tenantClaim: 'org_id' });
```

```python
@guard(leash, "payments.create", tenant_claim="org_id")
```

Login providers name these claims differently.
[login-providers.md](login-providers.md) lists the setting each one needs.

If there is no token to read, or you know the caller some other way, say so
yourself:

```ts
guardTool(leash, 'invoices.read', handler, {
  identify: (context, input) => ({ agentId: sessionOf(context).agent, userId: sessionOf(context).user }),
});
```

```python
@guard(leash, "invoices.read", identify=lambda call: Principal(agent_id=..., user_id=...))
```

In Python, `call` is a dict of everything the tool was called with, by
parameter name.

A caller the guard cannot identify is refused, and nothing is written into
anyone's record.

### What the agent is told

A call that is not carried out comes back as an MCP error result, in words
an agent can act on:

```
Refused. Rule 4 of the grant refuses "invoices.delete". Note on the rule: Agents never delete invoices. The action was not carried out.
```

A tool that returns an error result of its own (`isError`) is recorded as an
action that failed.

## 4. Say more about an action

Three optional functions make rules, approval requests and the record more
useful.

```ts
leash.defineAction('invoices.pay', {
  title: 'Pay an invoice',
  // What the rules may look at: the input, plus facts the input does not carry.
  args: async (input: { invoiceId: string }) => ({ ...input, amount: (await invoices.get(input.invoiceId)).amount }),
  // The call in words, for the person who is asked to approve it.
  describe: (input, args) => `Pay invoice ${input.invoiceId} (${args.amount} EUR)`,
});

leash.defineAction('employees.update', {
  // What the kit keeps of the input, in the record and in approval requests.
  redact: (input) => ({ ...(input as Record<string, unknown>), iban: '(left out)' }),
});
```

```python
leash.define_action(
    "invoices.pay",
    title="Pay an invoice",
    args=lambda input, principal: {**input, "amount": invoices.get(input["invoice_id"]).amount},
    describe=lambda input, args: "Pay invoice %s (%s EUR)" % (input["invoice_id"], args["amount"]),
)
leash.define_action("employees.update", redact=lambda input: {**input, "iban": "(left out)"})
```

- **`args`** is for rules about facts the agent does not send. A rule on
  `amount` is worth nothing if the tool only takes an invoice number, so
  look the amount up. `args` must return an object. If it fails, the call is
  refused; the agent is told only that the function failed, and the error
  itself goes to `onError`.
- **`describe`** is what the person reads before they say yes. Without it
  they see the action's name and its input.
- **`redact`** keeps things out of the record. It is handed a copy of the
  input and returns what to keep. The fingerprint of the call still covers
  the real input; see [the-record.md](the-record.md#what-is-kept-of-a-call)
  before relying on it for secrets. What `args` returns does not pass
  through `redact`, so leave secrets out of it.

One thing to get right with `args`: **your handler must act on the same
facts.** The rules, and the person who approved, judged the amount that
`args` returned. If the handler reads the amount again and it has changed,
it pays something nobody checked. Read it once, or have the handler refuse
when it differs.

## 5. Give grants

A grant is one customer's permission for one agent to act for one person.
Your product needs a place where a customer makes one: usually a settings
page, "Connect an assistant".

```ts
const grant = await leash.grants.create(
  {
    agentId: 'books-assistant', // what the agent's tokens carry as client id
    userId: 'ada',
    tenantId: 'acme',           // leave out if you have no customer accounts
    label: 'Bookkeeping assistant',
    rules: [
      { action: 'invoices.read', effect: 'allow' },
      { action: 'invoices.pay', effect: 'allow' },
      { action: 'invoices.pay', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
    ],
    limits: [
      { max: 100, per: 'day' },
      { action: 'invoices.pay', max: 3000, per: 'day', sum: 'amount' },
    ],
    expiresAt: new Date(Date.now() + 30 * 86400 * 1000),
  },
  { by: 'ada' },
);
```

```python
grant = leash.grants.create(
    agent_id="books-assistant",
    user_id="ada",
    tenant_id="acme",
    label="Bookkeeping assistant",
    rules=[
        {"action": "invoices.read", "effect": "allow"},
        {"action": "invoices.pay", "effect": "allow"},
        {"action": "invoices.pay", "effect": "approve", "when": [{"arg": "amount", "op": "gt", "value": 500}]},
    ],
    limits=[
        {"max": 100, "per": "day"},
        {"action": "invoices.pay", "max": 3000, "per": "day", "sum": "amount"},
    ],
    expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    by="ada",
)
```

An agent holds one live grant for one person in one account. Making a second
fails with `grant_exists`: change the first, or revoke it.

```ts
await leash.grants.get(grant.id);
await leash.grants.find({ agentId: 'books-assistant', userId: 'ada', tenantId: 'acme' });
await leash.grants.list({ tenantId: 'acme', status: 'active' });
await leash.grants.usage(grant.id);  // how much of each limit is used in the current period
await leash.grants.update(grant.id, { limits: [{ max: 200, per: 'day' }] }, { by: 'ada' });
```

```python
leash.grants.get(grant.id)
leash.grants.find(Principal(agent_id="books-assistant", user_id="ada", tenant_id="acme"))
leash.grants.list(tenant_id="acme", status="active")
leash.grants.usage(grant.id)
leash.grants.update(grant.id, by="ada", limits=[{"max": 200, "per": "day"}])
```

Start with the smallest grant that lets the agent do its job, and offer your
customers a few ready-made ones ("read only", "read and pay up to 500").
[rules-and-limits.md](rules-and-limits.md) describes everything a rule and a
limit can say.

**The calls in this step and the next two change what an agent may do. They
must only be reachable by a person you have authenticated, never with an
agent's token.** The kit records whatever you pass as `by`; it cannot check
that a person was really there.

## 6. Let a person decide

A call that a rule marks `approve` is not carried out. The kit opens a
request, tells your product, and tells the agent to come back.

Tell the person. `notify` is called once for every new request:

```ts
const leash = new Leash({
  store,
  notify: (approval) => void mailer.send(approval.userId, `Your assistant asks: ${approval.summary ?? approval.action}`),
});
```

```python
leash = Leash(store, notify=lambda approval: mailer.send(approval.user_id, approval.summary or approval.action))
```

The agent's call waits for `notify`, so start slow work and return. In
Python it is a plain function, not an async one. A problem in `notify` is
reported to `onError` and does not stop the request.

Show the requests, and take the answer:

```ts
const waiting = await leash.approvals.list({ tenantId: 'acme', status: 'pending' });
await leash.approvals.approve(id, { by: 'ada', note: 'Agreed on the phone.' });
await leash.approvals.reject(id, { by: 'ada', note: 'Wrong supplier.' });
```

```python
waiting = leash.approvals.list(tenant_id="acme", status="pending")
leash.approvals.approve(id, by="ada", note="Agreed on the phone.")
leash.approvals.reject(id, by="ada", note="Wrong supplier.")
```

Each request carries what to show: `summary` (from `describe`), `action`,
`input`, `args`, `reason` and `expiresAt`. Before you let someone decide a
request, check in your own code that it is theirs to decide: that it belongs
to their account (`tenantId`) and, if you want that, to them (`userId`). The
kit refuses one thing itself: `by` naming the agent that asked.

What the agent sees, and what happens next:

```
Not carried out: this action needs a person's approval first. Rule 3 of the grant asks for a person's approval
of "payments.create". Request ap_... is waiting for a decision until <time>. A person can decide it here:
https://books.example/approvals/ap_... Once it is approved, call this tool again with exactly the same arguments.
```

- The address comes from `approvalUrl`, which you pass to the guard:
  `approvalUrl: (approval) => 'https://books.example/approvals/' + approval.id`.
- After a yes, the agent sends **the same call again** and it is carried out,
  once. An approval belongs to one exact call: the action, every argument,
  and what `args` returned. It lasts a day; `approvalTtlSeconds` changes
  that.
- After a no, the same call is refused until the request expires.
- The limits are checked again when the approved call comes back.

A call can also wait for the person, for a while, instead of coming back:

```ts
guardTool(leash, 'payments.create', handler, { waitForApprovalMs: 60_000 });
```

```python
@guard(leash, "payments.create", wait_for_approval_ms=60_000)
```

Keep the wait shorter than the time-out of the agent's MCP client. If nobody
decides in time, the agent is told to come back, as above.

## 7. The off switch

```ts
await leash.grants.revoke(grant.id, { by: 'ada', reason: 'No longer needed.' });
await leash.grants.suspend(grant.id, { by: 'ada', reason: 'On holiday.' });
await leash.grants.resume(grant.id, { by: 'ada' });
await leash.grants.revokeAgent('books-assistant', { by: 'security@books.example', reason: 'Incident 42.' });
```

```python
leash.grants.revoke(grant.id, by="ada", reason="No longer needed.")
leash.grants.suspend(grant.id, by="ada", reason="On holiday.")
leash.grants.resume(grant.id, by="ada")
leash.grants.revoke_agent("books-assistant", by="security@books.example", reason="Incident 42.")
```

- **Revoke** is for good. The agent's next call is refused and its open
  requests are cancelled. To let the agent back in, make a new grant.
- **Suspend** pauses, and **resume** undoes it. An approval given while the
  grant is paused does not count until it is resumed.
- **Revoke an agent** revokes every grant that agent holds, in one account
  (`tenantId`) or in all of them. This is the switch for your own staff when
  an agent misbehaves for everyone.

Put the first two where your customer can reach them, next to the grant.
The switch applies from the agent's next call, on every server that shares
the store. It does not stop a call that was already let through, and it does
not touch the person's own login.

## 8. The record

Every grant, every decision by a person and every call by an agent becomes
an entry, whether the call was allowed or refused. (A call repeated while
its request still waits for a person adds nothing new.) You do nothing for
that. What is left to you is showing it and keeping it honest.

Show your customers what their agents did:

```ts
const entries = await leash.record.read({ tenantId: 'acme', agentId: 'books-assistant', limit: 500 });
for await (const entry of leash.record.entries({ tenantId: 'acme', types: ['action.denied'] })) { /* ... */ }
```

```python
entries = leash.record.read(tenant_id="acme", agent_id="books-assistant", limit=500)
for entry in leash.record.entries(tenant_id="acme", types=["action.denied"]):
    ...
```

Let them take it away, to check without trusting you:

```ts
for await (const line of leash.record.export({ tenantId: 'acme' })) response.write(line);
```

```python
for line in leash.record.export(tenant_id="acme"):
    response.write(line)
```

Keep it honest. Two settings, both explained in
[the-record.md](the-record.md):

```ts
const leash = new Leash({ store, recordKey: process.env.LEASH_RECORD_KEY });

const checkpoint = await leash.record.checkpoint({ tenantId: 'acme' }); // save this somewhere else, every day
const check = await leash.record.verify({ tenantId: 'acme', expect: checkpoint });
```

```python
leash = Leash(store, record_key=os.environ["LEASH_RECORD_KEY"])

checkpoint = leash.record.checkpoint(tenant_id="acme")
check = leash.record.verify(tenant_id="acme", expect=checkpoint)
```

`onRecord` is called with every new entry, for alerts or to copy entries to
the log system you already use.

**No record, no action.** If an entry cannot be written, the call is not
let through.

## 9. Before you go live

- [ ] Every tool an agent can reach is behind the guard. A tool that is not
      is neither limited nor recorded.
- [ ] The calls that give, change and revoke grants, and that approve and
      reject requests, need a person's login. No agent token reaches them.
- [ ] Before a person decides a request or changes a grant, your code checks
      that it belongs to their account.
- [ ] The agent and the person are read from the right claims for your login
      provider, and you have looked at a real token to be sure.
- [ ] A handler whose action has an `args` function acts on the facts `args`
      returned.
- [ ] Nothing secret goes into `args`, and `redact` takes out of the input
      what must not be kept.
- [ ] There is a `recordKey`, kept apart from the database.
- [ ] A checkpoint of every account's record is saved somewhere else on a
      schedule, and something checks the record against it.
- [ ] `onError` goes to where you look at errors.
- [ ] The store is backed up, as the rest of your data is.
- [ ] You have read [security-model.md](security-model.md).

## An HTTP API

The same guard goes in front of request handlers. `run` checks the call and
carries it out only if it may be; `httpAnswerFor` turns a refusal or a wait
into a response.

```ts
import { httpAnswerFor, principalFromClaims } from 'leash-kit';

app.post('/payments', async (request, response) => {
  const claims = request.auth;            // what your login layer validated
  const input = request.body;
  const result = await leash.run(
    { principal: principalFromClaims(claims, { tenantClaim: 'org_id' }), action: 'payments.create', input },
    () => payments.create(input),
  );
  if (result.status === 'done') return response.json(result.value);
  const answer = httpAnswerFor(result, { approvalUrl: (approval) => `https://books.example/approvals/${approval.id}` });
  response.status(answer.status).set(answer.headers).json(answer.body);
});
```

```python
from leash_kit import http_answer_for, principal_from_claims

@app.post("/payments")
def create_payment(request):
    who = principal_from_claims(request.auth, tenant_claim="org_id")
    result = leash.run(who, "payments.create", request.json, lambda: payments.create(request.json))
    if result.status == "done":
        return result.value
    answer = http_answer_for(result, approval_url=lambda approval: "https://books.example/approvals/%s" % approval.id)
    return Response(answer.body, status=answer.status, headers=answer.headers)
```

| The call | The answer |
| --- | --- |
| was carried out | yours |
| was refused | `403` with `{"error": "action_denied", "code", "message"}` |
| waits for a person | `202` with `{"status": "pending_approval", "approvalId", "expiresAt", "message"}` and `Retry-After`. Nothing was done. The agent sends the same request again later. |
| came from a caller the token does not identify | `principalFromClaims` raises a `LeashError` with code `identity`. Answer `403`. |
| could not be checked | `run` raises. Answer `503`. Never treat it as allowed. |

[examples/typescript/http-demo.ts](../examples/typescript/http-demo.ts) and
[examples/python/http_demo.py](../examples/python/http_demo.py) are complete
and run as they are.

In async Python, use `await leash.run_async(...)`. The handler may then be an
`async def`, and the kit's own work runs in a worker thread so the event
loop is never held up.

## Work that is not one function

`run` fits when one function does the work. When it does not (a job that is
queued, a stream), ask first and report afterwards:

```ts
const decision = await leash.authorize({ principal, action: 'reports.export', input });
if (decision.status !== 'allowed') return decision; // 'denied' or 'pending': do not carry it out

try {
  await startExport(input);
  await decision.complete();
} catch (error) {
  await decision.fail(error);
  throw error;
}
```

```python
decision = leash.authorize(who, "reports.export", input)
if decision.status != "allowed":
    return decision

try:
    start_export(input)
    decision.complete()
except Exception as error:
    decision.fail(error)
    raise
```

Call exactly one of the three on an allowed decision:

- `complete()`: the action was carried out.
- `fail(error)`: it was tried and failed. What it used of the limits stays
  used, because the kit cannot know how far it got.
- `release()`: it was not carried out after all. Its share of the limits and
  its approval are given back.

With `run`, a handler that returns normally counts as carried out, and one
that throws counts as failed. If your handler reports failure in its return
value, say how to read it:

```ts
await leash.run(request, handler, { outcome: (value) => (value.ok ? 'completed' : { failed: value.why }) });
```

```python
leash.run(who, action, input, handler, outcome=lambda value: "completed" if value["ok"] else {"failed": value["why"]})
```

Answer `'incomplete'` for a handler that did not carry the action out.

## When something goes wrong

- **The store is down.** The check cannot be completed, so nothing is
  allowed. An MCP tool answers "The permission check could not be completed,
  so the action was not carried out. Try again later." `run` and `authorize`
  raise.
- **Errors the kit raises on purpose** are `LeashError` with a `code`:
  `invalid_request`, `invalid_grant`, `grant_exists`, `not_found`,
  `wrong_state`, `identity`, `conflict` (safe to try again) and `store`.
- **Problems that must not stop a call in progress**, such as a failing
  `notify` or a closing entry that could not be written after the action
  ran, go to `onError(error, context)`. By default they are logged.
- **A failing `args` or `redact` function refuses the call.** The agent is
  told "The arguments of the call could not be read: the action's "args"
  function failed." The error itself goes to `onError`, with the context
  `args` or `redact`.
- **What an agent is told never includes what went wrong inside.** Messages
  about rules and limits are written to be shown. Errors from your store or
  your own functions are not passed on.
