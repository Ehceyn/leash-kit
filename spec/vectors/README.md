# Test vectors

Cases with their expected answers. Every implementation of the format must
reproduce them. Each file starts with an `about` field that says what it
holds.

Do not edit these files by hand. They are generated:

```
cd typescript
npm run vectors
```

and `npm test` fails when a file here differs from what the library
generates.

| File | Cases |
| --- | --- |
| `canonical.json` | `cases`: JSON values, their canonical text and its SHA-256. `hmac`: keys, texts and their HMAC-SHA-256. `repair`: text with half a surrogate pair and what it becomes. `digests`: calls and their fingerprints. |
| `numbers.json` | `cases`: 1411 numbers as IEEE 754 bits, with the text RFC 8785 writes them as and their value in millionths. The first ones are the samples from appendix B of the RFC. `micros`: millionths and the decimal text they are shown as. |
| `time.json` | `read`: times as people write them, and the one form they are stored in or the error they are refused with. `windows`: the period a moment falls in. `add`: adding seconds. |
| `names.json` | `keys`: who is calling, and the store keys that follow. `ids` and `actions`: which are accepted. `patterns`: which actions a pattern covers. |
| `policy.json` | `rules` and `limits`: as people write them, and the stored form or the error. `evaluate`: sets of rules, calls, and the verdict for each. |
| `limits.json` | `limits`: the name of each running total, and the limit in words. `plans`: what a call adds to each limit. `flow`: totals before a step, what the step does, and the totals after it. |
| `record.json` | Lists of entries, intact and tampered with in every way the format guards against, and what a check must report for each. |
| `scenario-bookkeeping.json`, `scenario-signed.json` | A whole session against the public interface: every call, every answer, then every record and every stored item at the end. |

## Reading the files

Where a case can fail, it holds either `ok` (the answer) or `error` (the
`code` and `message` of the error that must be raised).

Numbers that could lose digits in JSON are written as strings: millionths
(`"add": "1000000"`) and the bits of a double (`"bits": "3fb999999999999a"`).

In `record.json`, a case's `key` is the text of the key to check with, and
`options` may hold the checkpoints `expect` and `after`.

## The scenarios

A scenario is a list of `steps`. Each step names an operation (`op`) of the
public interface, such as `grants.create`, `authorize` or
`approvals.approve`, its `input`, and what to `expect`. The special
operation `clock` moves the time.

A scenario runs with a clock that starts at `start` and moves only when told
to, and with ids that count up (`gr_0001`, `ap_0002`, `ev_0003`), so that
every run gives the same bytes. After the last step, `records` holds the
entries of every chain and `store` every stored item. An implementation must
arrive at exactly these.

`typescript/test/scenario.ts` and `python/tests/scenario.py` are the two
runners.
