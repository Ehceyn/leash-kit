/**
 * For MCP servers: wrap a tool's handler so that every call goes through the
 * guard first.
 *
 * Works with both lines of the official TypeScript SDK:
 * `@modelcontextprotocol/server` (version 2) and `@modelcontextprotocol/sdk`
 * (version 1). It depends on neither; it only relies on the shape of the
 * handler they call.
 */
import { LeashError } from './errors.js';
import { checkActionName } from './policy.js';
import { principalFromClaims, type IdentityOptions } from './identity.js';
import type { Leash } from './leash.js';
import type { Approval, Denied, Outcome, Pending, Principal } from './types.js';
import { checkPrincipal, errorText } from './util.js';

/** The part of the SDK's `AuthInfo` that is read here. */
export interface AuthInfoLike {
  clientId?: unknown;
  extra?: Record<string, unknown> | undefined;
}

/** What a guarded tool answers when the call was not carried out. A valid MCP tool result. */
export interface NotCarriedOut {
  content: Array<{ type: 'text'; text: string }>;
  isError: true;
}

export interface GuardToolOptions extends IdentityOptions {
  /**
   * Works out who is calling. Left out, the caller is read from the access
   * token the SDK validated (`authInfo`): the agent from its client id, the
   * person from the `sub` your token verifier put in `authInfo.extra`.
   */
  identify?: (context: any, input: unknown) => Principal | Promise<Principal>;
  /** How long a call that needs approval waits for a person before answering "pending", in milliseconds. Default 0. */
  waitForApprovalMs?: number;
  /** The address where a person can decide a request. It is passed on to the agent, to show to its user. */
  approvalUrl?: (approval: Approval) => string;
}

/**
 * Reads the caller from the SDK's `AuthInfo`: the client id it carries, plus
 * the claims your token verifier stored in `extra` (`sub`, and `act` if the
 * token names an actor).
 */
export function principalFromAuthInfo(authInfo: AuthInfoLike | undefined | null, options: IdentityOptions = {}): Principal {
  if (typeof authInfo !== 'object' || authInfo === null) {
    throw new LeashError(
      'identity',
      'The caller could not be identified: the call carries no validated access token. Put the server behind bearer authentication, or pass "identify".',
    );
  }
  const claims: Record<string, unknown> = { ...(authInfo.extra ?? {}) };
  if (typeof authInfo.clientId === 'string' && authInfo.clientId !== '') claims.client_id = authInfo.clientId;
  return principalFromClaims(claims, options);
}

function notCarriedOut(text: string): NotCarriedOut {
  return { content: [{ type: 'text', text }], isError: true };
}

/**
 * The MCP tool result for a call that was refused or is waiting for
 * approval. The text is written for the agent: it says plainly that nothing
 * was done, and what to do next.
 */
export function toolResultFor(decision: Denied | Pending, options: Pick<GuardToolOptions, 'approvalUrl'> = {}): NotCarriedOut {
  if (decision.status === 'denied') {
    return notCarriedOut(`Refused. ${decision.message} The action was not carried out.`);
  }
  let where = '';
  if (options.approvalUrl !== undefined) where = ` A person can decide it here: ${options.approvalUrl(decision.approval)}`;
  return notCarriedOut(
    `Not carried out: this action needs a person's approval first. ${decision.message}${where} ` +
      'Once it is approved, call this tool again with exactly the same arguments.',
  );
}

function pick(context: unknown, ...path: string[]): unknown {
  let current: unknown = context;
  for (const key of path) {
    if (typeof current !== 'object' || current === null) return undefined;
    current = (current as Record<string, unknown>)[key];
  }
  return current;
}

/** How a tool's result should go on record. */
function toolOutcome(result: unknown): Outcome {
  // The handler asked the client for more input and will be called again: the action has not happened yet.
  if (pick(result, 'resultType') === 'input_required') return 'incomplete';
  if (pick(result, 'isError') === true) {
    const first = pick(result, 'content', '0', 'text');
    return { failed: typeof first === 'string' && first !== '' ? first : 'the tool reported an error' };
  }
  return 'completed';
}

/**
 * Wraps the handler of an MCP tool. Use the wrapped handler wherever you
 * would have used your own:
 *
 * ```ts
 * server.registerTool('pay_supplier', { inputSchema }, guardTool(leash, 'payments.create', async (input, ctx) => {
 *   ...
 * }));
 * ```
 *
 * On every call the wrapper identifies the caller, asks the guard, and then
 * either runs your handler or answers with an error result that tells the
 * agent the action was not carried out. How the action ended goes on record.
 *
 * The SDK validates a call's arguments against the tool's schema before it
 * calls the handler, so the rules see validated input.
 */
export function guardTool<Handler extends (...params: any[]) => any>(
  leash: Leash,
  action: string,
  handler: Handler,
  options: GuardToolOptions = {},
): Handler {
  // A name that could never be in a grant is a mistake in the code, and is said so at once.
  checkActionName(action);
  const guarded = async (...params: unknown[]): Promise<unknown> => {
    // A tool with an input schema is called with (input, context); one without, with (context).
    const hasInput = params.length >= 2;
    const input = hasInput ? params[0] : {};
    const context = hasInput ? params[1] : params[0];

    let principal: Principal;
    try {
      principal =
        options.identify !== undefined
          ? // What "identify" hands back is checked here, so that a caller it did not name is refused as unidentified.
            checkPrincipal(await options.identify(context, input))
          : principalFromAuthInfo((pick(context, 'http', 'authInfo') ?? pick(context, 'authInfo')) as AuthInfoLike, options);
    } catch (error) {
      // What the kit says about a caller it cannot identify is safe to pass on. Anything else may not be.
      leash.reportError(error, `identifying the caller of "${action}"`);
      const why = error instanceof LeashError && error.code === 'identity' ? errorText(error) : 'The caller could not be identified.';
      return notCarriedOut(`Refused. ${why} The action was not carried out.`);
    }

    const signal = pick(context, 'mcpReq', 'signal') ?? pick(context, 'signal');
    let handlerStarted = false;
    try {
      const result = await leash.run(
        {
          principal,
          action,
          input,
          ...(options.waitForApprovalMs === undefined ? {} : { waitForApprovalMs: options.waitForApprovalMs }),
          ...(signal instanceof AbortSignal ? { signal } : {}),
        },
        () => {
          handlerStarted = true;
          return handler(...params) as unknown;
        },
        { outcome: toolOutcome },
      );
      return result.status === 'done' ? result.value : toolResultFor(result, options);
    } catch (error) {
      // An error from your handler is yours: it goes on to the SDK as it would without the guard.
      if (handlerStarted) throw error;
      leash.reportError(error, `checking "${action}"`);
      return notCarriedOut(
        'Refused. The permission check could not be completed, so the action was not carried out. Try again later.',
      );
    }
  };
  return guarded as unknown as Handler;
}
