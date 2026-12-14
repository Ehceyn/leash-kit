# Your login provider

The kit does not log anyone in and does not validate tokens. Your login
layer does that. What the kit needs from a validated token is three names:

| | What it is | Where the kit looks by default |
| --- | --- | --- |
| **The person** | Whose data the agent works on. | `sub` |
| **The agent** | The application acting for that person. | `act.sub` if the token names an actor, otherwise `client_id`, otherwise `azp` |
| **The account** | The customer organisation, if your product has them. | nowhere, until you name the claim |

These defaults follow the standards:
[RFC 9068](https://www.rfc-editor.org/rfc/rfc9068.html) (access tokens as
JWTs: `sub` and `client_id`) and
[RFC 8693](https://www.rfc-editor.org/rfc/rfc8693.html), section 4.1 (the
`act` claim: the party acting for the subject). Providers differ from them
in small ways. Three settings cover most of the differences:

```ts
principalFromClaims(claims, { userClaim: 'uid', agentClaim: 'cid', tenantClaim: 'org_id' });
guardTool(leash, 'payments.create', handler, { tenantClaim: 'org_id' });
```

```python
principal_from_claims(claims, user_claim="uid", agent_claim="cid", tenant_claim="org_id")

@guard(leash, "payments.create", tenant_claim="org_id")
```

`agentClaim` replaces the whole search for the agent, `act` included. All
three name a claim at the top level of the token whose value is text.

A token in which the person and the agent are the same name is refused.
That is a token issued to an application acting for itself (the OAuth
client credentials grant), and a grant is always for an agent acting for a
person.

## First, look at a real token

**Do this before anything else.** Take an access token that a real agent
received from your provider, in the way agents will really get them, and
read its claims. A token for your own test user is issued differently from
one issued to a third-party agent and may not carry the same claims.

Then answer three questions:

1. Which claim names the person, and is it the id your product knows that
   person by? Some providers put a login name or a per-application id in
   `sub`.
2. Which claim names the application the token was issued to? That, and not
   a gateway in between, should be the agent.
3. Which claim names the customer account?

## What providers put in their tokens

This is what each provider's own documentation said on **11 December
2026**. Providers change, and your configuration can change what yours
issues. Treat the table as a place to start, and the real token as the
answer.

| Provider | The person | The application | The account | Settings |
| --- | --- | --- | --- | --- |
| [Auth0](https://auth0.com/docs/secure/tokens/access-tokens/access-token-profiles) | `sub` | `azp` by default; `client_id` with the RFC 9068 token profile | `org_id`, when organisations are used | `tenantClaim: 'org_id'` |
| [Okta](https://developer.okta.com/docs/guides/customize-tokens-returned-from-okta/main/) (custom authorization server) | `uid` is the user's id. `sub` is the login name unless you change it. | `cid` | none by default: add a claim of your own | `userClaim: 'uid'`, `agentClaim: 'cid'` |
| [Microsoft Entra ID](https://learn.microsoft.com/en-us/entra/identity-platform/access-token-claims-reference) | `oid` is the same across applications. `sub` differs for each application. | `azp` in version 2 tokens, `appid` in version 1 tokens | `tid` | `userClaim: 'oid'`, `tenantClaim: 'tid'`, and `agentClaim: 'appid'` for version 1 tokens |
| [WorkOS AuthKit](https://workos.com/docs/authkit/mcp) | `sub` | `client_id` | `org_id` | `tenantClaim: 'org_id'`. Not for its agent tokens: see below. |
| [Stytch Connected Apps](https://stytch.com/docs/api/connected-app-access-token) | `sub` | `client_id` | a claim of Stytch's own, `https://stytch.com/organization` | read the account with `identify` if it is not a plain id in your tokens |
| [Amazon Cognito](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-the-access-token.html) | `sub` | `client_id` | none by default | none. A token from the client credentials grant has `sub` equal to `client_id`: it names no person, and is refused. |
| [Keycloak](https://www.keycloak.org/securing-apps/token-exchange) | `sub` | `azp` | none by default | none |
| [Cloudflare `workers-oauth-provider`](https://github.com/cloudflare/workers-oauth-provider) | not in a token you read | | | `identify`: see below |

### Tokens that name an actor

Some providers issue a token "for a person, to an agent, through something
else": the token is exchanged along the way, and an `act` claim records who
is acting. By RFC 8693 the token's `sub` stays the person and `act.sub` is
the acting party. The kit follows that: when there is an `act.sub`, it is
the agent.

- **Auth0**
  ([on-behalf-of token exchange](https://auth0.com/docs/secure/call-apis-on-users-behalf/on-behalf-of-token-exchange))
  and **Okta**
  ([token exchange for AI agents](https://developer.okta.com/docs/guides/ai-agent-token-exchange/agent-to-agent/main/))
  document `act` in this sense. With Okta, set `userClaim: 'uid'` and leave
  `agentClaim` out, so that `act.sub` is read.
- **Microsoft Entra ID** does not issue `act`. Its agent identities are
  described in [their own claims](https://learn.microsoft.com/en-us/entra/agent-id/agent-token-claims).
- **WorkOS** agent tokens are documented
  [the other way round](https://workos.com/docs/authkit/agent-registration):
  `sub` is the agent and `act.sub` is the person. WorkOS also uses `act` for
  [impersonation](https://workos.com/docs/authkit/impersonation), where it
  names a member of your own staff. **The defaults would swap the person and
  the agent for these tokens.** Tell them apart yourself, with `identify`.

Whenever `act` can mean more than one thing in your tokens, do not rely on
the defaults.

### Saying who is calling yourself

`identify` replaces the kit's reading of the token with your own:

```ts
guardTool(leash, 'payments.create', handler, {
  identify: (context) => {
    const { clientId, extra } = context.http.authInfo;   // what your token verifier returned
    if (extra.sub_profile === 'ai_agent') {
      return { agentId: extra.sub, userId: extra.act.sub, tenantId: extra.org_id };
    }
    return principalFromClaims({ ...extra, client_id: clientId }, { tenantClaim: 'org_id' });
  },
});
```

```python
@guard(leash, "payments.create", identify=lambda call: Principal(agent_id=..., user_id=..., tenant_id=...))
```

Use it when:

- the token is not a JWT you can read. Cloudflare's `workers-oauth-provider`
  hands your code the properties you stored when the person consented
  (`props`), and those are what to return;
- the account is in a claim that is not plain text;
- `act` needs interpreting;
- agents come in some other way altogether, such as an API key that you
  look up.

Whatever `identify` returns is checked. If it returns nothing, or a name
that is empty, the call is refused as unidentified.

## With an MCP server

The MCP SDKs validate the token and hand the kit their own object, so the
mapping from claims starts in **your token verifier**:

- **TypeScript.** The verifier returns `AuthInfo`. The kit takes the agent
  from `clientId` and everything else from `extra`. Put the person's id in
  `extra.sub`, and copy the claims you need (`act`, the account):

  ```ts
  return { token, clientId: claims.azp, scopes, expiresAt: claims.exp, extra: { sub: claims.sub, org_id: claims.org_id } };
  ```

- **Python.** The verifier returns `AccessToken`. The kit takes the agent
  from `client_id`, the person from `subject`, and the rest from `claims`:

  ```python
  return AccessToken(token=token, client_id=claims["azp"], scopes=scopes, subject=claims["sub"], claims={"org_id": claims["org_id"]})
  ```

So with an MCP server, a provider that names the application `cid` or the
person `uid` needs no kit setting at all: your verifier puts each in its
place.

## What to choose as the agent's id

The agent's id is what your customers' grants are written against, so it
should be the same every time the same agent comes back.

- A client id that was registered once, by hand or through your provider's
  dashboard, is stable.
- **A client id from dynamic client registration is not.** An MCP client
  that registers itself gets a new id each time it registers, and anyone can
  register under any name. A grant for such an id tells you little about
  who holds it. If your product accepts self-registered clients, decide how
  a customer learns which application is behind an id before they grant it
  anything, and consider short expiry times on those grants.
- The kit records the id it is given. It cannot tell you whether the
  application behind it is the one it claims to be. That is your login
  provider's job.

## Corrections

If your provider is missing, or the table is wrong or out of date, please
open an issue or a pull request with a link to the provider's documentation.
See [CONTRIBUTING.md](../CONTRIBUTING.md).
