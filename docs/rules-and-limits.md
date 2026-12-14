# Rules and limits

A grant says what an agent may do with **rules**, and how much with
**limits**. This page shows how to write both, and what the kit does with
them. The exact definition, for someone writing another implementation, is
[spec/policy.md](../spec/policy.md).

The samples are JSON, which is how rules are stored. In TypeScript and in
Python you write the same thing as object literals or dicts.

## Rules

```json
{ "action": "payments.create", "effect": "approve", "when": [{ "arg": "amount", "op": "gt", "value": 500 }], "note": "Payments above 500 need a person." }
```

| Field | What it says |
| --- | --- |
| `action` | Which actions the rule is about: one name, a list of names, or a pattern. `payments.*` covers every name that starts with `payments.`. `*` covers everything. |
| `effect` | `allow`, `approve` (ask a person first) or `deny`. |
| `when` | Optional. Conditions on the call's arguments. The rule applies only when all of them hold. |
| `note` | Optional. A sentence for people. It is shown with the refusals and the approval requests the rule causes. |

A grant holds up to 200 rules. A field the kit does not know is refused, so
a misspelt `when` cannot quietly turn a narrow rule into a broad one.

### How a call is decided

All the rules about the action are looked at, not only the first that fits.

1. If any rule that fits says `deny`, the call is refused.
2. Otherwise, if any says `approve`, a person is asked.
3. Otherwise, if any says `allow`, the call goes through.
4. Otherwise the call is refused. **Nothing is allowed unless a rule allows
   it.**

So the order of the rules does not matter, and you can write a grant as a
broad permission with exceptions:

```json
[
  { "action": "payments.create", "effect": "allow" },
  { "action": "payments.create", "effect": "approve", "when": [{ "arg": "amount", "op": "gt", "value": 500 }] },
  { "action": "payments.create", "effect": "deny", "when": [{ "arg": "amount", "op": "gt", "value": 10000 }] },
  { "action": "payroll.*", "effect": "deny", "note": "Payroll is off limits." }
]
```

Up to 500 goes through. Above 500 a person is asked. Above 10,000 it is
refused, and nobody is asked.

### Conditions

```json
{ "arg": "supplier.country", "op": "in", "value": ["DE", "FR", "NL"] }
```

`arg` is the name of an argument, or a path into an object:
`supplier.country`. A path cannot reach into a list.

| `op` | `value` | Holds when the argument |
| --- | --- | --- |
| `eq` | a string, a number, `true` or `false` | equals the value |
| `ne` | the same | differs from the value |
| `in` | a list of strings, or of numbers | is one of them |
| `nin` | the same | is none of them |
| `lt`, `lte`, `gt`, `gte` | a number | is below, at most, above, at least the value |
| `exists` | `true` or `false` | is present, or is absent |

Like is compared with like. `"5"` is not `5`, and `true` is not `1`.

By default the rules see the call's input. An action's `args` function can
give them more: see [the guide](guide.md#4-say-more-about-an-action).

### When a condition cannot be checked

The agent chooses what it sends. It can leave `amount` out, or send
`"a lot"`. A condition then has no answer, and the kit does not guess:

- A rule that **refuses** or **asks a person** is applied anyway.
- A rule that **allows** is not.

With the grant above, a payment without an `amount` is refused: the rule
that refuses above 10,000 could not be checked, so it was applied. The agent
is told why:

```
Rule 3 of the grant refuses "payments.create". The rule could not be checked because "amount" is missing or of the wrong kind, so it was applied.
```

This is the property to rely on: **leaving an argument out, or sending it in
another form, never makes a call more permitted.**

It also means that a condition on an optional argument needs care. If
`urgent` is often absent, `{ "arg": "urgent", "op": "eq", "value": true }`
on a rule that refuses will refuse every call without it. Say what you mean
with `exists`, which can always be checked, or fill the argument in with
`args`.

### Writing rules that hold

- **Allow by name.** `{ "action": "*", "effect": "allow" }` allows actions
  you add next year.
- **Put conditions on rules that refuse or ask, not on the rule that
  allows**, where you can. "Allow payments; ask above 500" still asks when
  the amount is missing. "Allow payments up to 500" refuses when it is
  missing, which is safe too, but refuses for a reason the customer did not
  write.
- **A rule about a fact needs the fact.** If the tool takes an invoice
  number, a rule on `amount` has nothing to look at. Give the rules the
  amount with `args`.
- **Use `note`.** It is the only part of a rule that the agent and the
  person asked to approve will read.
- **Define your actions.** Then a rule naming an action that does not exist
  is refused when the grant is made.

## Limits

```json
{ "action": "payments.create", "max": 3000, "per": "day", "sum": "amount" }
```

| Field | What it says |
| --- | --- |
| `action` | Which calls count: a name, a list, or a pattern. Left out, every call counts. |
| `max` | The most allowed in one period. |
| `per` | `minute`, `hour`, `day`, `month`, or `grant` for the whole life of the grant. |
| `sum` | Left out, the limit counts calls. Given, it adds up that argument instead. |
| `note` | Optional. A sentence for people. |

A grant holds up to 50 limits. A call must fit under every limit that covers
it.

```json
[
  { "max": 100, "per": "day" },
  { "action": "payments.create", "max": 20, "per": "hour" },
  { "action": "payments.create", "max": 3000, "per": "day", "sum": "amount" },
  { "action": "reports.export", "max": 5, "per": "grant" }
]
```

At most 100 calls a day in all, 20 payments an hour, 3,000 paid a day, and
five exports ever.

### What to know about limits

- **Periods follow the UTC clock.** A day starts at 00:00 UTC, a month on
  the 1st. They are fixed periods, not sliding ones: an agent can use a
  day's allowance just before midnight UTC and another just after. If that
  matters, add a limit over a longer period.
- **A limit with `sum` needs a number.** A call without that argument, or
  with a negative one, or with text in its place, is refused. It is never
  counted as nothing.
- **Sums are exact.** 0.1 and 0.2 add up to 0.3. Amounts are kept to six
  decimal places; a number with more is rounded up, so rounding never lets
  more through than you allowed.
- **Limits hold under load.** Calls that arrive at the same moment cannot
  overshoot a limit between them.
- **What counts:** a call that was let through, whether or not the action
  then succeeded. A refused call does not count. A call waiting for a
  person does not count until it is approved and sent again. A call that was
  released gives its share back.
- **A call that needs approval is checked against the limits first.** Nobody
  is asked to approve a payment that the day's limit would stop anyway.
- **Changing `max` keeps what was used.** Changing the actions, the period
  or `sum` of a limit starts its count again.
- **`max` is at most 2^53 - 1**, the largest whole number that is exact in
  JSON. If your amounts are larger (some currencies are counted in very
  small units), give the rules a number in a larger unit with `args`.

`leash.grants.usage(grantId)` says where each limit stands. For the four
limits above, after one payment of 120:

| `limit` | `description` | `window` | `used` | `max` | `remaining` |
| --- | --- | --- | --- | --- | --- |
| 1 | at most 100 actions per day (UTC) | `2026-12-14` | 1 | 100 | 99 |
| 2 | at most 20 actions matching "payments.create" per hour | `2026-12-14T08` | 1 | 20 | 19 |
| 3 | a total "amount" of at most 3000 per day (UTC) for actions matching "payments.create" | `2026-12-14` | 120 | 3000 | 2880 |
| 4 | at most 5 actions matching "reports.export" over the life of the grant | `all` | 0 | 5 | 5 |

## Very large whole numbers

JSON numbers are exact for whole numbers up to 2^53 - 1
(9,007,199,254,740,991). Beyond that they hold only some whole numbers. Most
products never meet this. Those that pass 64-bit ids or tiny currency units
as numbers do.

- **In TypeScript** such a number has already lost its last digits when your
  server parsed the request. The kit judges, fingerprints and records the
  number your code has, which is the number your handler will act on.
- **In Python** the number arrives exact. The kit takes it when the number
  JSON writes for it reads back as exactly that number: 2^53 and 10^18 do,
  2^53 + 1 does not. **A call that holds any other number is refused**
  (`invalid_input`), wherever in the input the number is. The kit will not
  record, fingerprint or judge a number that is not the one your handler
  would act on. The agent is told:

  ```
  The arguments of the call could not be read: a number beyond what a JSON number holds exactly must be given as text.
  ```

  The same goes for a `Decimal` with more digits than a JSON number holds.

The same request can therefore be answered differently by the two
libraries, when it holds such a number: the TypeScript library judges the
rounded number, and the Python library refuses the call.

The way out is the same in both: **send ids as text**. In Python, where a
tool must take such a number, the guard's `input` option lets you hand the
kit the id as text. Where a rule needs to compare a very large number, give
it a smaller one with `args`.
