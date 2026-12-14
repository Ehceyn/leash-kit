# Rules and limits

Version 1.

A grant carries **rules**, which say what an agent may do, and **limits**,
which say how much. This document says how both are written, and exactly what
they mean for one call, so that two implementations always give the same
answer. `spec/vectors/policy.json`, `limits.json`, `names.json` and
`time.json` hold the cases.

## 1. Action names

An action is named by the product: `invoices.read`, `payments.create`.

A name is 1 to 128 characters from `A-Z a-z 0-9 _ . : / -`, and does not
start with `.`, `:`, `/` or `-`.

A **pattern** names one action or many:

| Pattern | Covers |
| --- | --- |
| `payments.create` | that action only |
| `payments.*` | every name that starts with `payments.` |
| `*` | every action |

`*` may appear only as the last character. What stands before it is compared
as plain text: `pay*` covers `pay`, `payments.create` and `payroll.run`.

## 2. Rules

A rule, as stored:

```json
{
  "action": ["payments.create"],
  "effect": "approve",
  "when": [{"arg": "amount", "op": "gt", "value": 500}],
  "note": "Payments above 500 need a second pair of eyes."
}
```

| Field | Meaning |
| --- | --- |
| `action` | A list of 1 to 100 patterns. The rule concerns a call when any of them covers the call's action. When writing a rule, a single pattern may be given as a string. |
| `effect` | `allow`, `approve` (ask a person first) or `deny`. |
| `when` | Optional. Up to 20 conditions on the call's arguments. The rule applies only when all of them hold. An empty list is the same as none. |
| `note` | Optional. A sentence for people, at most 500 characters. It is shown with the refusals and approval requests the rule causes. |

A grant holds at most 200 rules. A field other than these four is refused,
so that a misspelt `when` cannot silently turn a narrow rule into a broad
one.

### Conditions

```json
{"arg": "supplier.country", "op": "in", "value": ["DE", "FR", "NL"]}
```

`arg` names an argument by its path: `amount`, or `supplier.country` for a
field inside an object. A path is at most 200 characters; its parts are
separated by dots, and a part holds no dot, no white space and no control
character. A path cannot reach into a list.

| `op` | `value` | Holds when the argument… |
| --- | --- | --- |
| `eq` | a string, number or boolean | equals the value |
| `ne` | a string, number or boolean | differs from the value |
| `in` | a list of 1 to 1000 strings, or of numbers | is one of the values |
| `nin` | a list of 1 to 1000 strings, or of numbers | is none of the values |
| `lt`, `lte`, `gt`, `gte` | a number | is below, at most, above, at least the value |
| `exists` | `true` or `false` | is present (`true`), or absent (`false`) |

Values are compared like with like. `true` is not `1`, and `"5"` is not `5`.

### What a condition says when it cannot be checked

A condition has three possible answers: **yes**, **no**, and **cannot tell**.
It cannot tell when the argument is missing, when it is of another kind than
the condition compares with (a string where a number is compared, an object,
a list, `null`), or when a path leads through something that is not an
object. Only `exists` can always tell.

For a rule's conditions together: one **no** means the rule does not apply.
Otherwise one **cannot tell** leaves the rule undecided. Otherwise it
applies.

### Numbers that a JSON number cannot hold

A JSON number holds every whole number up to 2^53 - 1, and only some beyond
(section 1 of [record-format.md](record-format.md)). A call that holds a
number no JSON number holds exactly, anywhere in its input or in what the
rules are given, is refused before any rule is asked (`invalid_input`). It
is never judged as a nearby number.

The `value` of a condition MUST NOT be such a number either. Text with the
same digits is text, and is allowed.

This is the one place where the two libraries can answer the same request
differently. A JavaScript program has read `9007199254740993` as
9007199254740992 before the kit sees it, and the product acts on that
number, so the TypeScript library judges that number. A Python program has
read the exact number and would act on the exact number, so the Python
library refuses the call. It can therefore never allow such a request where
the TypeScript library refuses it or asks a person.

## 3. What the rules say about a call

Every rule whose patterns cover the action is considered, in order:

- A rule that does not apply is skipped.
- An undecided rule is **applied if its effect is `deny` or `approve`**, and
  **skipped if its effect is `allow`**.
- A rule that applies counts with its effect.

Then:

1. If any `deny` rule counts, the call is refused (`rule_denied`).
2. Otherwise, if any `approve` rule counts, the call needs a person's approval.
3. Otherwise, if any `allow` rule counts, the call is allowed.
4. Otherwise the call is refused (`not_allowed`).

The rule reported is the first one, in the order of the grant, with the
deciding effect.

Two properties follow, and the test vectors check them:

- **Nothing is allowed by default.** A grant with no rules allows nothing.
- **Leaving an argument out, or sending it in another form, never makes a
  call more permitted.** A rule that would restrict the call still does; a
  rule that would allow it does not.

## 4. Limits

A limit, as stored:

```json
{"action": ["payments.*"], "max": 2000, "per": "day", "sum": "amount"}
```

| Field | Meaning |
| --- | --- |
| `action` | A list of 1 to 100 patterns: the calls that count towards the limit. Left out when writing a limit, it is `["*"]`. |
| `max` | The most that is allowed in one period. Zero or more, at most 2^53 - 1. |
| `per` | `minute`, `hour`, `day`, `month`, or `grant` for the whole life of the grant. |
| `sum` | Optional. Without it the limit counts calls, and `max` is a whole number. With it the limit adds up this argument (a path, as in a condition), and `max` has at most 6 decimal places. |
| `note` | Optional. A sentence for people, at most 500 characters. |

A grant holds at most 50 limits. Unknown fields are refused.

### Periods

Periods are fixed and follow the UTC clock. They are named by the start of
the time's text (section 2 of [record-format.md](record-format.md)):

| `per` | Period of `2026-12-11T09:05:59.999Z` | Starts again |
| --- | --- | --- |
| `minute` | `2026-12-11T09:05` | every minute |
| `hour` | `2026-12-11T09` | every hour |
| `day` | `2026-12-11` | at 00:00 UTC |
| `month` | `2026-12` | on the 1st at 00:00 UTC |
| `grant` | `all` | never |

These are not sliding windows. An agent can use a whole day's allowance just
before midnight UTC and another just after.

### What a call costs

A call that counts towards a limit costs 1, or, for a limit with `sum`, the
value of that argument.

For a limit with `sum`, the argument must be a number that is zero or more.
If it is missing, negative or not a number, the call cannot be measured and
is **refused** (`invalid_input`). It is never counted as zero.

Amounts are kept as whole numbers of millionths, so that sums are exact: 0.1
and 0.2 add up to exactly 0.3. A number is read from the shortest decimal
text that names it (the canonical text of section 1 of
[record-format.md](record-format.md)): `199.99` is exactly 199,990,000
millionths. A number with more than six decimal places is rounded **up** to
the next millionth, so rounding can never let more through than was allowed.

### Running totals

A limit's running total is kept under a name that depends on what the limit
measures and not on how much it allows:

```
the first 16 hex digits of
SHA-256( canonical text of {"action": <patterns>, "per": <per>, "sum": <sum or null>} )
```

where the patterns are sorted by UTF-16 code units and listed once each.

So:

- Raising or lowering `max`, or changing `note`, keeps what was used so far.
- Changing the actions, the period or `sum` starts a new total. The total of
  a limit the grant no longer has is dropped.
- Two limits of one grant that measure the same thing share one total, and
  the lower `max` decides.

A call is let through only if **every** limit that covers it has room for
the whole cost: `used + cost <= max`. All the totals are raised together, in
one write that fails if another call changed them in the meantime, so calls
that arrive at the same moment cannot overshoot a limit between them.

### What counts

| The call was… | Counts towards the limits? |
| --- | --- |
| let through and carried out | yes |
| let through, attempted, and failed | yes: whether it took effect is not known |
| let through, and then released (not carried out after all) | no: its cost is given back |
| refused | no |
| waiting for a person's approval | no, not until it is approved and let through |

A call that needs approval is checked against the limits before a person is
asked, so nobody is asked to approve a call the limits would stop anyway. It
is checked again, and charged, when it is let through.

## 5. The order of the checks

For one call, in this order. The first that refuses ends it.

1. **The grant.** The agent holds a grant for this person (and tenant); it
   is not revoked, not suspended, and not past its expiry.
2. **The rules** (section 3).
3. **The limits**: can the call be measured, and is there room?
4. **Approval**, if the rules ask for it: has a person approved exactly this
   call, and is that approval unused and still in time?
5. **Reserve**: raise the totals, then mark the approval as used. If
   another call filled a limit in the meantime, the call is refused. If
   another call spent the approval in the meantime, the totals are lowered
   again and the steps start again from 1.
6. **Record**: write `action.allowed`. If that cannot be written, what was
   reserved is given back and the call is not let through.

Because every round starts at step 1, a grant that is revoked or suspended
while a call waits for approval stops that call.

## 6. Messages

Refusals and approval requests carry a sentence for the agent and for people,
such as `Rule 2 of the grant refuses "payments.create".` The wording is not
part of this format and may improve. The codes of section 4 of
[record-format.md](record-format.md) are what a program should test. The two
libraries in this repository do produce the same words, and the test vectors
hold them, so that a record written by one reads like a record written by the
other.
