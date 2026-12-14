# Security model

This page says what the kit defends against, what it relies on to do that,
and what it leaves to you. Read it before you put the kit in front of
anything that matters.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).

## The situation it is built for

A customer has let an AI agent into your product. The agent holds a real
access token and calls your real tools. Things that can then go wrong:

- The agent does more than the customer meant to permit.
- The agent is steered by text it read (a prompt injection) into doing
  something its user never asked for.
- The agent loops, and does a harmless thing ten thousand times.
- Something goes wrong, and afterwards nobody can say what the agent did,
  or the customer does not believe your account of it.
- The customer wants the agent stopped, now, without locking themselves out.

The kit puts a check in front of every action, a person in front of the
risky ones, a record behind all of them, and a switch next to them.

## What it relies on

Each of these is yours to provide. If one does not hold, what follows from
it does not hold either.

| The kit relies on | Because |
| --- | --- |
| **Your login layer validates every token**, and tells the kit truthfully which agent and which person it names. | The kit decides for a caller. It does not establish who the caller is. |
| **Every way an agent can act goes through the guard.** | A tool or an endpoint that is not guarded is neither limited nor recorded. |
| **The calls that give, change and revoke grants, and that decide requests, can only be made by a person you authenticated**, for things in their own account. | The kit records the name you pass as `by`. It cannot check that a person was there. |
| **Your store keeps its promises**, and is not writable by people who should not write to it. | Limits, single-use approvals and the off switch all rest on the store. See [stores.md](stores.md). |
| **Your handler acts on what was checked.** | The rules judge the input, and what `args` returned. A handler that acts on something else acts unchecked. |
| **Your servers' clocks are right.** | Expiry times and the periods of limits come from the clock of the server that handles the call. |

## What it defends against

**An agent doing what no rule allows.** Nothing is allowed by default. A
rule that refuses beats one that asks, which beats one that allows, whatever
their order.

**An agent getting past a rule by what it sends.** A rule that refuses or
asks is applied when its condition cannot be checked: the argument is
missing, or text where a number belongs. A rule that allows is not. A limit
that adds up an argument refuses a call without a usable one. Leaving
something out, or sending it in another form, never makes a call more
permitted. The shared test vectors and the tests of both libraries check
this property.

**Calls that arrive together.** Twenty calls against a limit of five let
five through. The totals are raised in one write that fails if another call
changed them, so there is no moment between the check and the count.

**An approval used for something else, or twice.** An approval is tied to a
fingerprint of the action, the whole input and what the rules saw. A call
that differs in any argument needs its own. It is marked as used in a write
that only one call can win, and it expires.

**An agent approving its own request.** `by` naming the agent is refused.
This is a guard against a wiring mistake. The real protection is the row
above: the deciding call must need a person's login.

**An agent that should have stopped.** The grant is read on every call. A
revoked or suspended grant refuses the next call on every server that
shares the store, and revoking cancels the open requests. An approval given
while a grant is paused does not count until the grant is resumed.

**An action without a trace.** The entry that says a call was let through
is written before the action runs. If it cannot be written, the action does
not run.

**A record changed afterwards.** Each entry carries the hash of the one
before it. Editing, removing, inserting or reordering entries breaks the
chain, and anyone with a copy can see that. With a signing key, someone who
can write to the database but does not have the key cannot produce entries
that pass. With a checkpoint kept elsewhere, cutting entries off the end and
rewriting the whole record are caught too. See
[the-record.md](the-record.md).

**Failures of its own.** When the store is down, or returns something the
kit does not recognise, the call is not allowed. A failed check is never
read as a yes.

**Telling an agent too much.** What an agent is told is written to be
shown: the rule, the limit, the request. Errors from your store and from
your own functions (`identify`, `args`, `redact`, `describe`) are reported
to you through `onError`, and not passed on.

**A product function that changes what it is handed.** `redact` and
`describe` are given copies. Whatever they do to them, the rules judge the
call as it was sent.

**Stored rules that are not rules.** A grant's rules and limits are checked
again every time the grant is read. A stored grant with a rule the kit
would not have written is refused, not half understood.

## What it does not defend against

**An unguarded path.** If the agent can reach the same data another way,
the kit does not know. Check your tool list and your API routes against the
guard, and check again when you add one.

**A stolen token.** An access token is a bearer credential. Whoever holds
an agent's token is that agent, within its grant. The grant limits the
damage and the switch ends it; neither tells you the token was stolen. Short
token lifetimes are your login provider's part.

**Someone who can write to your database.** The record shows tampering.
**Grants, running totals and approval requests do not.** Someone with write
access to the store can give an agent a grant, reset a total or mark a
request approved by writing a row. What they cannot do is make the record
agree: an action that was let through under a grant nobody gave has no
`grant.created` entry behind it, and an approval nobody gave has no
`approval.approved` entry. That is found by reading the record, not
prevented. Limit who can write to the store.

**Someone who holds the signing key and the database** can rewrite the
record. Only a checkpoint kept elsewhere catches that.

**A person who approves without reading.** The kit shows them what you give
it: the action, the input and the sentence from `describe`. If that sentence
is vague, or wrong, or the fifteenth of the hour, they will say yes. Make
`describe` exact, and ask for approval seldom enough that it is read.

**An agent that asks too often.** A refused call and a call waiting for a
person do not count towards limits. An agent can therefore fill the record
with refusals, and a person's inbox with requests, each for a slightly
different call. Put an ordinary rate limit in front of your server, and
group your notifications.

**Harm inside the grant.** If the grant allows payments up to 500, an agent
that was misled can make payments up to 500, to anyone the rules allow. The
kit narrows what can go wrong. It does not judge whether an allowed action
is wise.

**What happens between the check and the action.** The check and your
handler are two steps. A fact can change in between; that is why a handler
must act on what `args` returned. The off switch works from the next call,
and does not stop one already let through.

**An action that half happened.** If your handler fails midway, the record
says it was allowed and that it failed. Whether the payment left is for
your own systems to say. What the call used of the limits stays used.

**Secrets that are easy to guess.** `redact` keeps a value out of the
record, but the fingerprint of the call still covers it. A short value can
be found by trying candidates. See
[the-record.md](the-record.md#what-is-kept-of-a-call).

**Text you show to people.** Inputs, notes and summaries come from agents
and from people. The kit stores them as they are. Escape them where you
display them, as you would any text from outside.

**Periods at their edges.** Limits use fixed periods on the UTC clock. A
day's allowance can be used just before midnight and another just after.

## The two languages

The TypeScript and the Python library are tested to give the same answer
for the same call, down to the stored bytes. There is one known exception:
a whole number beyond 2^53 - 1 that a JSON number cannot hold exactly.
JavaScript has rounded it before the kit sees it, and the TypeScript library
judges the rounded number, which is the one the product acts on. Python has
it exact, and the Python library refuses the call. See
[rules-and-limits.md](rules-and-limits.md#very-large-whole-numbers).

## What the kit itself does

- It makes no network connection.
- It has no dependencies. The MCP adapters use the MCP SDK your server
  already has.
- It reads and writes only the store you give it. `leash-kit verify` reads
  one file.
- It runs no code from a grant. Rules are data: names, comparisons and
  numbers.
