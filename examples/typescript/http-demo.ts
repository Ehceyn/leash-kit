/**
 * The same guard in front of an ordinary HTTP API, for products that let
 * agents in through their API instead of an MCP server. This starts the API,
 * makes the requests an agent would make, and prints the answers.
 *
 *   node http-demo.ts
 */
import { createServer, type IncomingMessage } from 'node:http';
import type { AddressInfo } from 'node:net';

import { Leash, LeashError, MemoryStore, httpAnswerFor, principalFromClaims } from 'leash-kit';

// ---------------------------------------------------------------- the kit

const leash = new Leash({ store: new MemoryStore() });
leash.defineAction('payments.create', { describe: (input: { supplier: string; amount: number }) => `Pay ${input.amount} EUR to ${input.supplier}` });
leash.defineAction('invoices.delete');

const grant = await leash.grants.create({
  agentId: 'books-assistant',
  userId: 'ada',
  rules: [
    { action: 'payments.create', effect: 'allow' },
    { action: 'payments.create', effect: 'approve', when: [{ arg: 'amount', op: 'gt', value: 500 }] },
  ],
  limits: [{ action: 'payments.create', max: 3000, per: 'day', sum: 'amount' }],
});

// ---------------------------------------------------------------- the API

/**
 * Stands in for the product's own check of the access token. It returns what
 * a validated token says: who the person is (`sub`), and which application
 * the token was issued to (`client_id`).
 */
function claimsOf(authorization: string | undefined): Record<string, unknown> | undefined {
  return authorization === 'Bearer token-of-the-assistant' ? { sub: 'ada', client_id: 'books-assistant' } : undefined;
}

async function jsonBody(request: IncomingMessage): Promise<unknown> {
  let text = '';
  for await (const chunk of request.setEncoding('utf8')) text += chunk;
  return text === '' ? {} : JSON.parse(text);
}

const api = createServer(async (request, response) => {
  const send = (status: number, body: unknown, headers: Record<string, string> = {}) =>
    response.writeHead(status, { 'content-type': 'application/json', ...headers }).end(JSON.stringify(body));

  /** One guarded action: checked by the kit, carried out only if the kit lets it through. */
  const guarded = async (action: string, input: unknown, work: () => unknown): Promise<void> => {
    const claims = claimsOf(request.headers.authorization);
    if (claims === undefined) return void send(401, { error: 'invalid_token' });
    try {
      const result = await leash.run({ principal: principalFromClaims(claims), action, input }, work);
      if (result.status === 'done') return void send(200, result.value);
      // Refused: 403. Waiting for a person: 202, and the agent sends the same request again later.
      const answer = httpAnswerFor(result, { approvalUrl: (approval) => `https://books.example/approvals/${approval.id}` });
      send(answer.status, answer.body, answer.headers);
    } catch (error) {
      // The check itself could not be completed (the store is down, say). That is never "allowed".
      console.error(error);
      send(error instanceof LeashError && error.code === 'identity' ? 403 : 503, { error: 'check_failed' });
    }
  };

  const invoice = /^\/invoices\/([A-Z0-9-]+)$/.exec(request.url ?? '');
  if (request.method === 'POST' && request.url === '/payments') {
    const input = (await jsonBody(request)) as { supplier: string; amount: number };
    await guarded('payments.create', input, () => ({ paid: input.amount, to: input.supplier }));
  } else if (request.method === 'DELETE' && invoice !== null) {
    await guarded('invoices.delete', { id: invoice[1] }, () => ({ deleted: invoice[1] }));
  } else {
    send(404, { error: 'not_found' });
  }
});

await new Promise<void>((resolve) => api.listen(0, '127.0.0.1', resolve));
const base = `http://127.0.0.1:${(api.address() as AddressInfo).port}`;

// -------------------------------------------------------------- the agent

// Ids and times differ from run to run. Leaving them out keeps the printout the same every time.
const steady = (text: string) => text.replace(/(gr|ap)_[0-9a-f]{32}/g, '$1_...').replace(/\d{4}-\d\d-\d\dT[0-9:.]+Z/g, '<time>');
const say = (text = '') => console.log(steady(text));

async function agentSends(method: string, path: string, body?: unknown, token = 'token-of-the-assistant'): Promise<void> {
  const response = await fetch(base + path, {
    method,
    headers: { authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'content-type': 'application/json' }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const retry = response.headers.get('retry-after');
  say(`${method} ${path}${body === undefined ? '' : ' ' + JSON.stringify(body)}`);
  say(`  ${response.status}${retry === null ? '' : ` (Retry-After: ${retry})`} ${await response.text()}`);
}

await agentSends('POST', '/payments', { supplier: 'Hartmann GmbH', amount: 120 });
await agentSends('POST', '/payments', { supplier: 'Nordwind Logistik', amount: 1200 });

say();
say('Ada approves the request in the product. The agent sends the same request again.');
say();
for (const request of await leash.approvals.list({ status: 'pending' })) await leash.approvals.approve(request.id, { by: 'ada' });
await agentSends('POST', '/payments', { supplier: 'Nordwind Logistik', amount: 1200 });

say();
await agentSends('DELETE', '/invoices/INV-1042');
await agentSends('POST', '/payments', { supplier: 'Hartmann GmbH', amount: 1900 });
await agentSends('POST', '/payments', { supplier: 'Hartmann GmbH', amount: 5 }, 'something-else');

say();
say('Ada switches the agent off.');
say();
await leash.grants.revoke(grant.id, { by: 'ada' });
await agentSends('POST', '/payments', { supplier: 'Hartmann GmbH', amount: 5 });

await new Promise((resolve) => api.close(resolve));
