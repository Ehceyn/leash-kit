"""The bookkeeping MCP server, to try with an agent of your own.

    python mcp_server.py

serves http://127.0.0.1:3000/mcp and keeps its state in books.db (SQLite).
Connect any MCP client that can send a bearer token, with the token
"token-of-the-assistant". In a second terminal, be the person:

    python person.py grant        give the assistant its grant
    python person.py requests     see what waits for a decision
    python person.py approve <request id>
    python person.py off          the off switch

Both processes work on the same file. So would the TypeScript example.
"""

import os

from books import build_server, create_leash
from leash_kit import SqliteStore

port = int(os.environ.get("PORT", "3000"))
url = "http://127.0.0.1:%d/mcp" % port
leash = create_leash(SqliteStore(os.environ.get("BOOKS_DB", "books.db")))

print("Bookkeeping MCP server: %s" % url)
print("Bearer token for the agent: token-of-the-assistant")
print('Until "python person.py grant" has been run, every call is refused: the agent holds no grant.', flush=True)

build_server(leash, url).run("streamable-http", host="127.0.0.1", port=port)
