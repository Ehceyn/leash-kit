/**
 * The bookkeeping MCP server, to try with an agent of your own.
 *
 *   node mcp-server.ts
 *
 * serves http://127.0.0.1:3000/mcp and keeps its state in books.db (SQLite).
 * Connect any MCP client that can send a bearer token, with the token
 * "token-of-the-assistant". In a second terminal, be the person:
 *
 *   node person.ts grant        give the assistant its grant
 *   node person.ts requests     see what waits for a decision
 *   node person.ts approve <request id>
 *   node person.ts off          the off switch
 *
 * Both processes work on the same file. So would the Python example.
 */
import { SqliteStore } from 'leash-kit/sqlite';

import { createLeash, listen } from './books.ts';

const leash = createLeash(new SqliteStore(process.env.BOOKS_DB ?? 'books.db'));
const server = await listen(leash, Number(process.env.PORT ?? 3000));

console.log(`Bookkeeping MCP server: ${server.url}`);
console.log('Bearer token for the agent: token-of-the-assistant');
console.log('Until "node person.ts grant" has been run, every call is refused: the agent holds no grant.');
