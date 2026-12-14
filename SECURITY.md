# Security

## Reporting a vulnerability in leash-kit

Please report it privately, not in a public issue.

On the project's GitHub page, open the **Security** tab and choose
**Report a vulnerability**. That opens a private report that only the
maintainers can see.

Tell us what you found, how to reproduce it, which library (TypeScript or
Python) and which version you used. We will confirm that we received it, and
tell you what we plan to do.

## What counts

leash-kit decides whether an agent may act, and keeps the record of what it
did. Any of these is a vulnerability:

- A call is let through that the grant does not allow: past a rule, past a
  limit, without the approval a rule asks for, with an approval given for a
  different call or already used, or after the grant was revoked, suspended
  or expired.
- A call is let through, or an action runs, when the check could not be
  completed.
- An action runs without an entry in the record.
- A record that was edited, cut or reordered passes a check that should
  catch it.
- The two libraries give different answers for the same call, in a way that
  lets through in one what the other would stop.
- Something an agent sends makes the kit fail in a way that stops other
  callers, or shows an agent what it should not see.

[docs/security-model.md](docs/security-model.md) says what the kit relies on
and what it leaves to the product that uses it. Something listed there under
"What it does not defend against" is a known limit and not a vulnerability,
though we are glad to hear how it could be made narrower.

## What the kit does with your data

See "What leaves your machine" in the [README](README.md): nothing does.
