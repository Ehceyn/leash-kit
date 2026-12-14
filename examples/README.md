# Examples

A pretend bookkeeping product, "books", in TypeScript and in Python. Ada
lets an assistant into her books: it may read invoices, pay suppliers up to
3,000 a day, must ask her above 500, and may never delete anything.

Every example runs as it is, with no account and no network beyond your own
machine. The two languages print the same; [check.mjs](check.mjs) proves it
on every change.

| | TypeScript | Python | What it shows |
| --- | --- | --- | --- |
| The four parts, no network | [walkthrough.ts](typescript/walkthrough.ts) | [walkthrough.py](python/walkthrough.py) | A grant, an approval, limits, the off switch, and a record that shows when it was edited. Start here. |
| An MCP server and an agent | [mcp-demo.ts](typescript/mcp-demo.ts) | [mcp_demo.py](python/mcp_demo.py) | A guarded MCP server over real HTTP with bearer authentication, and what an agent is told. |
| An HTTP API | [http-demo.ts](typescript/http-demo.ts) | [http_demo.py](python/http_demo.py) | The same guard in front of ordinary request handlers. |
| A server to try yourself | [mcp-server.ts](typescript/mcp-server.ts), [person.ts](typescript/person.ts), [agent.ts](typescript/agent.ts) | [mcp_server.py](python/mcp_server.py), [person.py](python/person.py), [agent.py](python/agent.py) | A server that keeps running, a command line for the person, and a stand-in agent. |
| The product itself | [books.ts](typescript/books.ts) | [books.py](python/books.py) | The MCP server the examples share. Everything the kit adds to it is marked "leash-kit". |

## Setting up

**TypeScript.** Node 22.18 or newer, which runs `.ts` files directly.

```
cd typescript            # the library, at the top of this repository
npm install
npm run build
cd ../examples/typescript
npm install
```

**Python.** Python 3.10 or newer.

```
cd examples/python
pip install ../../python          # the library
pip install -r requirements.txt   # the MCP SDK, for the MCP examples
```

## The walkthrough

```
node walkthrough.ts
python walkthrough.py
```

There is no agent here. The calls an agent would make are written out, so
that what the kit answers is easy to follow. The output is in
[expected/walkthrough.txt](expected/walkthrough.txt).

Give it a file name and it also writes the record to that file, to try the
command line on:

```
node walkthrough.ts record.jsonl
npx leash-kit verify record.jsonl
```

```
python walkthrough.py record.jsonl
python -m leash_kit verify record.jsonl
```

Then change a digit in the file and check it again.

## An MCP server and an agent

```
node mcp-demo.ts
python mcp_demo.py
```

This starts the bookkeeping MCP server on a free port, connects an MCP
client to it with an access token, and prints what the agent is told:

```
  pay_supplier {"supplier":"Hartmann GmbH","amount":120}
    > Paid 120.00 EUR to Hartmann GmbH.
  delete_invoice {"id":"INV-1042"}
    ! Refused. Rule 4 of the grant refuses "invoices.delete". Note on the rule: Agents never delete invoices. The action was not carried out.
  pay_supplier {"supplier":"Nordwind Logistik","amount":1200}
    ! Not carried out: this action needs a person's approval first. Rule 3 of the grant asks for a person's approval of "payments.create". Request ap_... is waiting for a decision until <time>. A person can decide it here: https://books.example/approvals/ap_... Once it is approved, call this tool again with exactly the same arguments.
```

The whole output is in [expected/mcp-demo.txt](expected/mcp-demo.txt).

## An HTTP API

```
node http-demo.ts
python http_demo.py
```

```
POST /payments {"supplier":"Nordwind Logistik","amount":1200}
  202 (Retry-After: 30) {"status":"pending_approval","approvalId":"ap_...", ...}

Ada approves the request in the product. The agent sends the same request again.

POST /payments {"supplier":"Nordwind Logistik","amount":1200}
  200 {"paid":1200,"to":"Nordwind Logistik"}
```

The whole output is in [expected/http-demo.txt](expected/http-demo.txt).

## A server to try yourself

Start the server. It listens on http://127.0.0.1:3000/mcp and keeps its
state in `books.db`, a SQLite file in the current folder.

```
node mcp-server.ts
```

In a second terminal, be the agent and the person in turn:

```
node agent.ts list_invoices                  # refused: there is no grant yet
node person.ts grant                         # Ada gives the grant
node agent.ts list_invoices
node agent.ts pay_supplier '{"supplier":"Nordwind Logistik","amount":1200}'
node person.ts requests                      # what waits for Ada
node person.ts approve <request id>
node agent.ts pay_supplier '{"supplier":"Nordwind Logistik","amount":1200}'
node person.ts usage
node person.ts off                           # the off switch
node agent.ts list_invoices                  # refused
node person.ts record
node person.ts export record.jsonl
```

The Python files do the same: `python mcp_server.py`, `python person.py
grant`, `python agent.py list_invoices`.

**The two languages work on the same file.** Run the TypeScript server and
decide its requests with `python person.py`, or the other way round. Start
both from the same folder, or point both at one file with `BOOKS_DB`.

| Setting | Meaning | Default |
| --- | --- | --- |
| `PORT` | The port the server listens on. | `3000` |
| `BOOKS_DB` | The SQLite file. | `books.db` |
| `BOOKS_URL` | Where `agent` finds the server. | `http://127.0.0.1:3000/mcp` |

To use an MCP client of your own instead of `agent`, connect it to the
address above and have it send the bearer token `token-of-the-assistant`.

## What is pretend

- **The login.** The server accepts one fixed token and reads from it that
  the agent is `books-assistant` and the person is `ada`. A real server
  validates tokens from a login provider:
  [docs/login-providers.md](../docs/login-providers.md).
- **The person's side.** `person` is a command line that works straight on
  the database. In a real product these are pages behind the person's own
  login, and nothing an agent's token can reach.
- **The product.** Nothing is paid and nothing is deleted.

## Checking the examples

```
PYTHON=/path/to/python node check.mjs
```

runs every demo in both languages and compares each with `expected/`, then
runs the two scripts that make every call the documentation shows
([guide-check.ts](typescript/guide-check.ts),
[guide_check.py](python/guide_check.py)). `node check.mjs --write` writes
`expected/` anew from the TypeScript demos.
