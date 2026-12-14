/**
 * Working out who is calling from an access token that the product's login
 * system has already checked.
 *
 * The kit does not log anyone in and does not validate tokens. It reads the
 * claims of a token that was validated before the call reached it. This file
 * is the only place that knows about token formats; when the standards for
 * agent identity settle, this is the part to replace.
 *
 * The claims it reads:
 *
 * - `sub`: the person (RFC 9068, RFC 7662).
 * - `act.sub`: the party acting for that person, when the token was issued by
 *   token exchange for delegation (RFC 8693, section 4.1).
 * - `client_id`, or `azp`: the application the token was issued to.
 */
import { LeashError } from './errors.js';
import type { Principal } from './types.js';

export interface IdentityOptions {
  /** The claim that holds the customer account (organisation, workspace), such as `org_id`. Left out, there are no tenants. */
  tenantClaim?: string;
  /** The claim that holds the agent's id, when your login system puts it somewhere other than the standard claims. */
  agentClaim?: string;
  /** The claim that holds the person's id, when it is not `sub`. */
  userClaim?: string;
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined;
}

/**
 * Reads the caller from the claims of a validated access token.
 *
 * The person is `sub`. The agent is `act.sub` when the token names an actor,
 * and otherwise the client the token was issued to (`client_id`, or `azp`).
 *
 * Throws `LeashError` (`identity`) when either is missing, or when the token
 * was issued to an application acting for itself (`sub` equal to the client),
 * because then there is no person the agent acts for.
 */
export function principalFromClaims(claims: Record<string, unknown>, options: IdentityOptions = {}): Principal {
  if (typeof claims !== 'object' || claims === null) {
    throw new LeashError('identity', 'The caller could not be identified: there are no token claims.');
  }
  const userId = text(claims[options.userClaim ?? 'sub']);
  if (userId === undefined) {
    throw new LeashError(
      'identity',
      `The caller could not be identified: the token has no "${options.userClaim ?? 'sub'}" claim naming the person.`,
    );
  }
  let agentId: string | undefined;
  if (options.agentClaim !== undefined) {
    agentId = text(claims[options.agentClaim]);
  } else {
    const actor = claims.act;
    if (typeof actor === 'object' && actor !== null) agentId = text((actor as Record<string, unknown>).sub);
    agentId ??= text(claims.client_id) ?? text(claims.azp);
  }
  if (agentId === undefined) {
    throw new LeashError(
      'identity',
      options.agentClaim !== undefined
        ? `The caller could not be identified: the token has no "${options.agentClaim}" claim naming the agent.`
        : 'The caller could not be identified: the token names no agent (no "act.sub", "client_id" or "azp" claim).',
    );
  }
  if (agentId === userId) {
    throw new LeashError(
      'identity',
      'The token was issued to an application acting for itself, not for a person. A grant is always for an agent acting for a person.',
    );
  }
  const principal: Principal = { agentId, userId };
  if (options.tenantClaim !== undefined) {
    const tenantId = text(claims[options.tenantClaim]);
    if (tenantId === undefined) {
      throw new LeashError('identity', `The caller could not be identified: the token has no "${options.tenantClaim}" claim.`);
    }
    principal.tenantId = tenantId;
  }
  return principal;
}
