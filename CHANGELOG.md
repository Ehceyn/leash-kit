# Changes

## 0.1.1

- The Python source archive now carries the test vectors (`spec/vectors`), so
  the tests packed in it run on their own. In 0.1.0, 26 of them could not find
  the vectors outside the repository.

Both libraries behave exactly as in 0.1.0. Nothing in them changed but the
version number.

## 0.1.0

The first version. Two libraries, for TypeScript and for Python, that behave
the same and can share one database.

- **Grants**: one per agent, person and customer account. Rules that allow,
  ask a person or refuse, with conditions on the arguments of a call. Limits
  that count calls or add up an amount, per minute, hour, day, month or for
  the life of the grant.
- **Approvals**: a request for a person, tied to one exact call, good for
  one use and for a limited time.
- **The record**: one entry for every grant, decision and call, each
  carrying the hash of the one before. A signing key, checkpoints, an export
  as JSON Lines, and `leash-kit verify` to check an export without the
  product that wrote it.
- **The off switch**: revoke or suspend one grant, or every grant of one
  agent.
- **Adapters** for MCP servers (the official SDKs: `@modelcontextprotocol/server`
  2 and `@modelcontextprotocol/sdk` 1 for TypeScript, `mcp` 2 for Python) and
  helpers for ordinary HTTP APIs.
- **Stores**: SQLite and in-memory, and a check for stores of your own.
- **The format**, written down in `spec/` with test vectors that both
  libraries reproduce: the record, rules and limits, and what is stored.

Known limits are listed under "What it does not do" in the README and in
`docs/security-model.md`.
