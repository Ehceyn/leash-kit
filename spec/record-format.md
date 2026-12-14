# The record format

Version 1.

The record is the list of everything that happened to grants, approval
requests and agent actions. It is written so that anyone who holds a copy can
check that nothing in it was changed, removed, inserted or reordered. This
document says exactly how it is written and how it is checked, so that it can
be read and checked by software other than this kit.

The words MUST and MUST NOT are used as in RFC 2119.

## 1. JSON values and their canonical text

Everything in the record is JSON.

Every value has one **canonical text**, defined by
[RFC 8785](https://www.rfc-editor.org/rfc/rfc8785) (the JSON Canonicalization
Scheme):

- No white space between tokens.
- The members of an object are sorted by key. Keys are compared by their
  UTF-16 code units.
- A number is written the way ECMAScript writes it (`Number.prototype.toString`):
  `100`, `0.1`, `1e+21`, `1.5e-7`. Negative zero is written `0`.
- A string is written with the shortest escapes: `\"`, `\\`, `\b`, `\f`,
  `\n`, `\r`, `\t`, and `\u00XX` in lowercase hex for the other characters
  below U+0020. Every other character is written as itself, in UTF-8.

Further rules of this format:

- A string MUST be well-formed Unicode. Half a surrogate pair cannot be
  written. (The kit replaces one with U+FFFD before a value is stored.)
- A number MUST be finite. Numbers are IEEE 754 doubles, as in ECMAScript. A
  double holds every whole number up to 2^53 - 1 in either direction, and
  only some of the whole numbers beyond.
- Where the kit is handed a number in a type that holds more than a double
  does (a Python `int` or `Decimal`, a JavaScript `bigint`), it takes the
  number only when the canonical text of the nearest double reads back, as a
  decimal, as exactly that number. `9007199254740992` (2^53), `1e+22` and
  `199.99` do. `9007199254740993` does not, and neither does 2^60, which is
  written `1152921504606847000`. Any other number MUST be refused and never
  rounded: the record would show, and the fingerprint would cover, a number
  that is not the one the caller holds. So two different numbers never have
  the same canonical text.
- A reader that hashes or compares a number it read from JSON text MUST take
  it as the nearest double, whatever its own language makes of a long run of
  digits. ECMAScript writes the double 1.2345678901234568e+20 as
  `123456789012345680000`, which is the shortest text that reads back as
  that double and not its exact value.
- A value is nested at most 64 levels deep.

`spec/vectors/canonical.json` and `spec/vectors/numbers.json` hold values,
their canonical text and their hashes.

## 2. Times

A time is a string in exactly this form, always in UTC, always with three
decimals:

```
2026-12-11T10:05:00.000Z
```

Two such strings sort in the order of the moments they name. The range is
`0001-01-01T00:00:00.000Z` to `9999-12-31T23:59:59.999Z`. Anything finer than
a millisecond is dropped, not rounded.

## 3. An entry

An entry is a JSON object. These fields are in every entry:

| Field | Type | Meaning |
| --- | --- | --- |
| `v` | number | The format version. Always `1`. |
| `chain` | string | Which record the entry belongs to: the tenant's id, or `""` for a product without tenants. |
| `seq` | number | The entry's position in its record. The first entry is `1`, and every entry is one more than the entry before it. |
| `id` | string | The entry's id. The kit writes `ev_` and 32 lowercase hex digits. |
| `time` | string | When the entry was written (section 2). |
| `type` | string | What happened (section 4). |
| `prev` | string | The `hash` of the entry before this one. For the first entry: 64 zeros. |
| `alg` | string | How `hash` was computed: `sha256` or `hmac-sha256`. |
| `hash` | string | The hash of this entry (section 5): 64 lowercase hex digits. |

These fields appear in the entries that section 4 names them for. A field
that does not apply is left out; it is never written as `null`. The one
exception is `input`, which holds whatever JSON value the agent sent, and
that value may be `null`.

| Field | Type | Meaning |
| --- | --- | --- |
| `agent` | string | The agent's id. |
| `user` | string | The id of the person the agent acts for. |
| `tenant` | string | The id of the customer account. Left out when the product has no tenants. |
| `grant` | string | The grant's id. The kit writes `gr_` and 32 lowercase hex digits. |
| `action` | string | The action's name, such as `payments.create`. |
| `input` | any | The input of the call, as the kit was allowed to keep it (section 6). |
| `args` | object | What the rules looked at, when that is not the input itself (section 6). |
| `inputDigest` | string | The fingerprint of the call (section 6). |
| `reason` | object | Why a call was refused or needs approval: `code`, `message`, and `rule` or `limit` when one decided. |
| `rule` | number | The position, counting from 1, of the rule that let the call through. |
| `limit` | number | Inside `reason`: the position, counting from 1, of the limit that was in the way. |
| `approval` | string | An approval request's id. The kit writes `ap_` and 32 lowercase hex digits. |
| `approvedBy` | string | Who approved the call. |
| `by` | string | The person who did what the entry records. |
| `note` | string | A sentence from that person, or from the kit. |
| `ref` | string | The `id` of the earlier entry this one follows up on. |
| `error` | string | Why an action failed. At most 500 characters, then `…`. |
| `detail` | object | Further facts, by entry type. |

A reader MUST accept fields it does not know. They are covered by the hash
like any other field.

## 4. Entry types

### Grants

| Type | Written when | Fields |
| --- | --- | --- |
| `grant.created` | A grant is given. | `agent`, `user`, `tenant`, `grant`, `by`, `detail` |
| `grant.updated` | Its rules, limits, label or expiry change. | `agent`, `user`, `tenant`, `grant`, `by`, `detail` |
| `grant.suspended` | It is paused. | `agent`, `user`, `tenant`, `grant`, `by`, `note` |
| `grant.resumed` | It is allowed to work again. | `agent`, `user`, `tenant`, `grant`, `by`, `note` |
| `grant.revoked` | It is ended for good. | `agent`, `user`, `tenant`, `grant`, `by`, `note` |

`detail` holds what the grant permits from then on: `rules`, `limits`, and
`label` and `expiresAt` when it has them, in the stored form that
[policy.md](policy.md) describes. Reading the record in order therefore
tells what an agent was permitted at any moment.

`note` is the reason the person gave, if they gave one.

### Approval requests

| Type | Written when | Fields |
| --- | --- | --- |
| `approval.requested` | A call needs a person's approval and no usable request for it exists. | `agent`, `user`, `tenant`, `grant`, `action`, `input`, `args`, `inputDigest`, `approval`, `reason`, `detail` |
| `approval.approved` | A person says yes. | `agent`, `user`, `tenant`, `grant`, `action`, `inputDigest`, `approval`, `by`, `note` |
| `approval.rejected` | A person says no. | the same |
| `approval.cancelled` | The grant was revoked or replaced while the request was open or approved. | the same; `by`, when known, is the person whose action led to it |
| `approval.expired` | Nobody decided in time, or an approval was not used in time. | `agent`, `user`, `tenant`, `grant`, `action`, `inputDigest`, `approval` |

In `approval.requested`, `reason.code` is `approval_required`, `reason.rule`
is the rule that asked, and `detail` holds `expiresAt` and, when the product
describes the action in words, `summary`.

### Actions

| Type | Written when | Fields |
| --- | --- | --- |
| `action.denied` | A call is refused. Nothing was carried out. | `agent`, `user`, `tenant`, `action`, `input`, `args`, `inputDigest`, `grant`, `reason` |
| `action.allowed` | A call is let through. Written before the action runs. | `agent`, `user`, `tenant`, `action`, `input`, `args`, `inputDigest`, `grant`, `rule`, `approval`, `approvedBy` |
| `action.completed` | The action was carried out. | `agent`, `user`, `tenant`, `grant`, `action`, `inputDigest`, `ref` |
| `action.failed` | The action was attempted and failed. Whether it took effect is not known. | the same, and `error` |
| `action.released` | The action was not carried out after all. What the call used of the limits, and its approval, were given back. | `agent`, `user`, `tenant`, `grant`, `action`, `inputDigest`, `ref` |

`ref` is the `id` of the `action.allowed` entry. An `action.allowed` entry
with no entry that refers to it means the product never reported how the
action ended.

In `action.denied`, `reason.code` is one of:

| Code | Meaning |
| --- | --- |
| `no_grant` | The agent holds no grant for this person. |
| `grant_revoked` | The grant was revoked. |
| `grant_suspended` | The grant is paused. |
| `grant_expired` | The grant ran out of time. |
| `rule_denied` | A rule of the grant refuses the call. `reason.rule` says which. |
| `not_allowed` | No rule of the grant allows the call. |
| `limit_exceeded` | A limit is reached. `reason.limit` says which. |
| `approval_rejected` | A person rejected this call. |
| `invalid_input` | The call's arguments could not be read, or a limit could not measure them. |

When the arguments could not be read at all, `action.denied` has no `input`,
`args` or `inputDigest`. `grant` is left out when there is no grant.

## 5. The hash

To compute the hash of an entry:

1. Take the entry without its `hash` field.
2. Write it as canonical text (section 1) and encode that as UTF-8.
3. If `alg` is `sha256`: the hash is the SHA-256 of those bytes.
   If `alg` is `hmac-sha256`: it is the HMAC-SHA-256 of those bytes under the
   record's key.
4. Write the result as 64 lowercase hex digits.

`prev`, `seq` and `chain` are part of what is hashed. An entry therefore
vouches for its own content, its position, the record it belongs to and,
through `prev`, every entry before it.

The key of a signed record is at least 16 bytes. A key given as text is its
UTF-8 bytes.

With `sha256` anyone can check the record, and anyone who can rewrite the
whole store can rewrite the record to match. With `hmac-sha256` only a holder
of the key can write entries that pass the check, and only a holder of the
key can check. Section 8 says what else a checkpoint adds.

## 6. What is kept of a call

**The input** is the arguments the agent sent, as JSON. A call with no input
has the input `{}`.

**The arguments the rules see** (`args`) are an object. By default they are
the input when the input is an object, and `{}` otherwise. A product can
supply its own, to add facts the rules need and the input does not carry.

**The fingerprint** of a call is

```
SHA-256( canonical text of {"action": <name>, "args": <args>, "input": <input>} )
```

as 64 lowercase hex digits, over the real input and the real `args`. An
approval is tied to this value, so it cannot be spent on a call that differs
in any way. `spec/vectors/canonical.json` holds examples under `digests`.

**What the entry keeps** may be less than what was hashed:

- A product can supply a function that takes out of the input what must not
  be kept. The entry's `input` is what that function returns.
- An `input` or `args` whose canonical text is longer than the configured
  size (32,768 bytes unless set otherwise) is replaced by
  `{"_omitted": "too large to keep", "bytes": <size>}`.
- `args` is kept only when the product supplied its own. Otherwise the rules
  saw the input, and it is not written twice.

The fingerprint proves which input a call had to someone who has that input.
It does not hide a redacted value that is easy to guess: someone who can try
every candidate can compare fingerprints.

## 7. An exported record

A record is exported as text in UTF-8, without a byte order mark: one entry
per line, each line the canonical text of the entry followed by a line feed
(U+000A). This is JSON Lines.

A reader MUST split lines at the line feed and nowhere else. Canonical text
never holds a raw line feed, but it can hold characters that some tools take
for line breaks (U+0085, U+2028, U+2029), and those belong to their line.

The readers in this kit also accept a byte order mark at the start of the
file, a carriage return before a line feed, and lines that are empty or hold
only spaces and tabs. None of these change the result, because an entry is
hashed from its parsed value and not from the bytes of its line.

One file holds one record (one `chain`).

## 8. Checking a record

Given the entries in order, a key if the record is signed, and optionally a
checkpoint saved earlier, a checker MUST report a problem when any of these
is not so:

For every entry:

1. It is a JSON object, and `seq` is a whole number from 1 to 2^53 - 1.
2. `v` is the number `1`.
3. `chain` is a string. `hash` and `prev` are 64 lowercase hex digits.
4. `alg` is `sha256` or `hmac-sha256`. If a key was given, `alg` is
   `hmac-sha256`: otherwise someone without the key could replace signed
   entries with unsigned ones. If no key was given, `alg` is `sha256`,
   because a signed entry cannot be checked without its key.
5. `hash` equals the hash computed as in section 5.

For the first entry:

6. If its `seq` is 1, `prev` is 64 zeros.
7. If its `seq` is more than 1, the entries are a slice of a record. Their
   link to what came before can be checked only against a checkpoint of the
   entry just before the slice (`after`): its `seq` is one less, and its hash
   equals `prev`. Without such a checkpoint the checker reports that the link
   was not checked.

For every later entry:

8. `seq` is one more than the `seq` of the entry before it.
9. `prev` equals the `hash` of the entry before it.
10. `chain` equals the `chain` of the first entry.

For the record as a whole, when a checkpoint (`expect`) was given:

11. The entry at the checkpoint's position has the checkpoint's hash.
12. The entries reach the checkpoint's position.

The result names the position of each problem. A checker may stop listing
after 20 problems and say how many more there are; it MUST still report that
the record is not intact.

### What the check proves

Passing rules 1 to 10 proves that the entries are consistent with each other:
no entry was edited, and none was removed from the middle, inserted or
reordered.

It does not prove that the record is complete or original. Two changes leave
a consistent record behind:

- **Cutting entries off the end.**
- **Rewriting the whole record**, by someone who can write to the store and,
  for a signed record, also holds the key.

A **checkpoint** settles both. It is the position and hash of the last entry
at some moment:

```json
{"seq": 152, "hash": "9f2c…"}
```

written on the command line as `152:9f2c…`. Kept somewhere the keeper of the
record cannot reach (another system, an e-mail to an auditor, a printed
page), it proves at any later check that every entry up to that position is
still exactly what it was. Rule 12 catches a record cut back to before the
checkpoint, and rule 11 a rewritten one. Entries added after the checkpoint
are protected by the next checkpoint, so take one regularly.

`spec/vectors/record.json` holds lists of entries, intact and tampered with
in each of these ways, with the result a checker must give.

## 9. Writing a record

A writer MUST:

- give every entry the next position of its chain, with no gaps;
- never change or remove an entry once written;
- write `action.allowed` before the action it permits is carried out, and not
  carry the action out if the entry could not be written.

Several writers may add to one chain at once. The store accepts an entry only
at the next free position ([storage.md](storage.md)), so a writer that loses
the race reads the new last entry and tries again with the next position and
the new `prev`.

## 10. Versions

`v` is `1` for every entry this document describes. A change that a version 1
checker would get wrong will use a new number. New entry types and new
optional fields do not: readers accept what they do not know (section 3).
