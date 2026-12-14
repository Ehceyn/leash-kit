/**
 * The guard. Every action an agent wants to carry out goes through
 * `authorize` (or `run`, which also records how the action ended):
 *
 * 1. Who is calling, and do they hold a grant that is in force?
 * 2. What do the grant's rules say: allow, ask a person, or refuse?
 * 3. Is there room left under the grant's limits?
 * 4. If a person must approve: has one, for exactly this call?
 * 5. Write it down. Only then may the action run.
 *
 * If any step cannot be completed, the action does not run.
 */
import { Approvals, type ApprovalState } from './approvals.js';
import { NotJsonError, callDigest, canonicalize, isObject, toJson } from './canonical.js';
import { RETRIES, type Context } from './context.js';
import { LeashError } from './errors.js';
import { Grants } from './grants.js';
import { addCharges, firstExceeded, limitId, limitMessage, planCharges, readCounters, subtractCharges, type Charge } from './limits.js';
import { checkActionName, evaluateRules } from './policy.js';
import { RecordLog, readKey, type EntryFields } from './record.js';
import type { Store } from './store.js';
import type {
  ActionOptions,
  ActionRequest,
  Allowed,
  Approval,
  Decision,
  Denied,
  DenyCode,
  Grant,
  Json,
  JsonObject,
  Outcome,
  Pending,
  RecordEntry,
  RunOptions,
  RunResult,
} from './types.js';
import { checkPrincipal, compact, errorText, isoTime, keys, newId } from './util.js';

export interface LeashOptions {
  /** Where grants, approval requests, usage and the record are kept. */
  store: Store;
  /**
   * A secret that signs every entry of the record (HMAC-SHA-256). With it,
   * someone who can write to the store but does not have the key cannot forge
   * entries. At least 16 bytes; 32 random bytes is a good key. Text is read
   * as UTF-8.
   */
  recordKey?: string | Uint8Array;
  /** How long an approval request stays open, and an approval stays usable, in seconds. Default one day. */
  approvalTtlSeconds?: number;
  /**
   * Called when a new approval request is waiting, so the product can tell
   * the person: an e-mail, a push message, a badge in the interface. The
   * agent's call waits for this function, so start slow work and return.
   */
  notify?: (approval: Approval) => void | Promise<void>;
  /** Called with every entry after it is added to the record. For alerts, or to copy entries elsewhere. */
  onRecord?: (entry: RecordEntry) => void;
  /** Called with problems that must not stop the call in progress. By default they are printed with `console.error`. */
  onError?: (error: unknown, context: string) => void;
  /** The clock. For tests. */
  now?: () => Date;
  /**
   * Inputs larger than this many bytes are left out of the record and of
   * approval requests; their fingerprint is still kept. Default 32768.
   */
  maxStoredInputBytes?: number;
  /** How often a call that waits for approval looks again, in milliseconds. Default 1000. */
  approvalPollMs?: number;
  /** Makes ids. For tests that need the same ids on every run; leave it out otherwise. */
  ids?: (prefix: string) => string;
}

/** A failure of one of the product's own functions. What it says is for the product, never for the agent. */
class ProductFunctionError extends Error {
  readonly what: 'args' | 'redact';
  readonly failure: unknown;

  constructor(what: 'args' | 'redact', failure: unknown) {
    super(`the action's "${what}" function failed`);
    this.what = what;
    this.failure = failure;
  }
}

/** Calls one of the product's functions. */
async function ask<T>(what: 'args' | 'redact', call: () => T | Promise<T>): Promise<T> {
  try {
    return await call();
  } catch (error) {
    throw new ProductFunctionError(what, error);
  }
}

/** What is known about a call once its arguments have been read. */
interface Call {
  input: Json;
  args: JsonObject;
  digest: string;
  /** Fields for record entries about this call. */
  entry: Partial<EntryFields>;
  /** The input and arguments as the kit may keep them. */
  shown: { input: Json; args: JsonObject | undefined };
  summary: string | undefined;
}

export class Leash {
  /** Create, change, pause and revoke grants. */
  readonly grants: Grants;
  /** List approval requests, and say yes or no to them. */
  readonly approvals: Approvals;
  /** Read, export and check the record. */
  readonly record: RecordLog;

  readonly #ctx: Context;
  readonly #actions = new Map<string, ActionOptions>();
  readonly #maxStoredInputBytes: number;

  constructor(options: LeashOptions) {
    if (typeof options !== 'object' || options === null || typeof options.store !== 'object' || options.store === null) {
      throw new LeashError('invalid_request', 'Leash needs a store: new Leash({ store })');
    }
    const clock = options.now ?? (() => new Date());
    const onError =
      options.onError ??
      ((error: unknown, context: string) => {
        console.error(`leash-kit: ${context}:`, error);
      });
    const ttl = options.approvalTtlSeconds ?? 86400;
    if (!Number.isFinite(ttl) || ttl <= 0) {
      throw new LeashError('invalid_request', 'approvalTtlSeconds must be a number above zero');
    }
    const key = readKey(options.recordKey);
    this.record = new RecordLog({
      store: options.store,
      now: clock,
      onError,
      ...(key === undefined ? {} : { key }),
      ...(options.ids === undefined ? {} : { newId: options.ids }),
      ...(options.onRecord === undefined ? {} : { onRecord: options.onRecord }),
    });
    this.#ctx = {
      store: options.store,
      log: this.record,
      now: () => isoTime(clock()),
      newId: options.ids ?? newId,
      onError,
      knownActions: () => (this.#actions.size === 0 ? undefined : new Set(this.#actions.keys())),
      approvalTtlSeconds: ttl,
      approvalPollMs: Math.max(10, options.approvalPollMs ?? 1000),
      notify: options.notify,
    };
    this.#maxStoredInputBytes = Math.max(0, options.maxStoredInputBytes ?? 32768);
    this.approvals = new Approvals(this.#ctx);
    this.grants = new Grants(this.#ctx, this.approvals);
  }

  /**
   * Tells the kit about one of the product's actions. Optional, and worth
   * doing: once any action is defined, a grant whose rules can match none of
   * the defined actions is refused as a likely typing mistake.
   */
  defineAction<Input = any>(name: string, options: ActionOptions<Input> = {}): this {
    this.#actions.set(checkActionName(name), options as ActionOptions);
    return this;
  }

  /** The names of the actions the product has defined. */
  get actions(): string[] {
    return [...this.#actions.keys()];
  }

  /**
   * Decides whether an agent may carry out an action now.
   *
   * - `allowed`: go ahead, then call exactly one of `complete()`, `fail(error)`
   *   or `release()` on the answer, so the record shows how it ended.
   * - `denied`: do not carry it out. `message` says why.
   * - `pending`: do not carry it out. A person has been asked; when they
   *   approve, the same call will be allowed, once.
   *
   * Throws when the check itself could not be completed (the store is down,
   * for example). Treat that as "not allowed".
   */
  async authorize(request: ActionRequest): Promise<Decision> {
    if (typeof request !== 'object' || request === null) {
      throw new LeashError('invalid_request', 'authorize needs { principal, action, input }');
    }
    const principal = checkPrincipal(request.principal);
    const action = checkActionName(request.action);
    const chain = principal.tenantId ?? '';
    const who: Partial<EntryFields> = { agent: principal.agentId, user: principal.userId, tenant: principal.tenantId, action };

    const deny = async (entry: Partial<EntryFields>, denied: Omit<Denied, 'status' | 'action'>): Promise<Denied> => {
      const result: Denied = compact({ status: 'denied' as const, action, ...denied });
      await this.record.append(chain, {
        type: 'action.denied',
        ...entry,
        grant: denied.grantId,
        reason: compact({ code: denied.code, message: denied.message, rule: denied.rule, limit: denied.limit }),
      });
      return result;
    };

    const waitMs = request.waitForApprovalMs ?? 0;
    if (typeof waitMs !== 'number' || !Number.isFinite(waitMs) || waitMs < 0) {
      throw new LeashError('invalid_request', 'waitForApprovalMs must be a number of milliseconds, zero or more');
    }
    const waitUntil = Date.now() + waitMs;

    // 1. Read the call.
    let call: Call;
    try {
      call = await this.#readCall(action, request, who);
    } catch (error) {
      if (error instanceof LeashError && error.code !== 'invalid_request') throw error;
      // The agent is told only what the kit itself has to say. What went wrong inside the
      // product's own functions may hold what an agent must not see: that goes to the product.
      let message = 'The arguments of the call could not be read.';
      if (error instanceof ProductFunctionError) {
        this.#ctx.onError(error.failure, error.what);
        message = `The arguments of the call could not be read: ${error.message}.`;
      } else if (error instanceof NotJsonError || error instanceof LeashError) {
        message = `The arguments of the call could not be read: ${errorText(error)}.`;
      } else {
        this.#ctx.onError(error, 'reading the call');
      }
      return deny(who, { code: 'invalid_input', message });
    }

    // Steps 2 to 7 start again when something they rest on changed under them:
    // an approval was spent by another call, or time passed while waiting for a
    // person. Each round reads the grant anew, so a grant that was paused or
    // revoked in the meantime stops the call.
    for (let attempt = 0; attempt < RETRIES; attempt++) {
      // 2. The grant.
      const grant = await this.grants.find(principal);
      const now = this.#ctx.now();
      const refusal = this.#grantRefusal(grant, principal.agentId, principal.userId, now);
      if (grant === undefined || refusal !== undefined) {
        return deny(call.entry, { ...(refusal as { code: DenyCode; message: string }), grantId: grant?.id });
      }

      // 3. The rules.
      const verdict = evaluateRules(grant.rules, action, call.args);
      if (verdict.effect === 'deny') {
        return deny(call.entry, {
          code: verdict.rule === undefined ? 'not_allowed' : 'rule_denied',
          message: verdict.message,
          grantId: grant.id,
          rule: verdict.rule,
        });
      }
      const rule = verdict.rule as number;

      // 4. The limits.
      const plan = planCharges(grant.limits, action, call.args, now);
      if (!plan.ok) {
        return deny(call.entry, { code: 'invalid_input', message: plan.message, grantId: grant.id, limit: plan.limit });
      }
      const overLimit = (exceeded: { charge: Charge; used: bigint }) =>
        deny(call.entry, {
          code: 'limit_exceeded',
          message: limitMessage(grant.limits[exceeded.charge.limit - 1]!, exceeded.charge, exceeded.used),
          grantId: grant.id,
          limit: exceeded.charge.limit,
        });

      // 5. A person's approval, if the rules ask for it.
      let approved: Extract<ApprovalState, { status: 'approved' }> | undefined;
      if (verdict.effect === 'approve') {
        // No point asking a person about a call the limits would stop anyway.
        const exceeded = firstExceeded(await this.#counters(grant.id), plan.charges);
        if (exceeded !== undefined) return overLimit(exceeded);
        const state = await this.approvals.forCall(
          {
            grant,
            action,
            input: call.shown.input,
            args: call.shown.args,
            digest: call.digest,
            rule,
            reason: verdict.message,
            summary: call.summary,
            entry: call.entry,
          },
          { ms: Math.max(0, waitUntil - Date.now()), signal: request.signal },
        );
        // The grant was revoked meanwhile, or time passed while waiting: look at the grant again.
        if (state.status === 'cancelled' || (state.status === 'approved' && state.waited)) continue;
        if (state.status === 'pending') {
          const pending: Pending = {
            status: 'pending',
            action,
            message: `${verdict.message} Request ${state.approval.id} is waiting for a decision until ${state.approval.expiresAt}.`,
            approval: state.approval,
          };
          return pending;
        }
        if (state.status === 'rejected') {
          const { approval } = state;
          return deny(call.entry, {
            code: 'approval_rejected',
            message:
              `${approval.decidedBy ?? 'A person'} rejected this call (request ${approval.id}).` +
              (approval.note === undefined ? '' : ` Note: ${approval.note}`),
            grantId: grant.id,
            rule,
          });
        }
        approved = state;
      }

      // 6. Take the call's share of the limits, then spend the approval.
      const exceeded = await this.#reserve(grant, plan.charges);
      if (exceeded !== undefined) return overLimit(exceeded);
      if (approved !== undefined && !(await this.approvals.use(approved))) {
        // Someone else spent or changed the approval in the meantime. Give the share back and look again.
        await this.#release(grant.id, plan.charges);
        continue;
      }
      const undo = async () => {
        try {
          await this.#release(grant.id, plan.charges);
          if (approved !== undefined) await this.approvals.restore(approved);
        } catch (error) {
          this.#ctx.onError(error, 'giving back what a call used');
        }
      };

      // 7. Write it down. No record, no action.
      const followUp: Partial<EntryFields> = compact({
        agent: principal.agentId,
        user: principal.userId,
        tenant: principal.tenantId,
        grant: grant.id,
        action,
        inputDigest: call.digest,
      });
      let entry: RecordEntry;
      try {
        entry = await this.record.append(chain, {
          type: 'action.allowed',
          ...call.entry,
          grant: grant.id,
          rule,
          approval: approved?.approval.id,
          approvedBy: approved?.approval.decidedBy,
        });
      } catch (error) {
        await undo();
        throw error;
      }

      let settled = false;
      const once = (work: () => Promise<void>) => async () => {
        if (settled) return;
        settled = true;
        await work();
      };
      const allowed: Allowed = compact({
        status: 'allowed' as const,
        action,
        principal,
        grantId: grant.id,
        rule,
        approvalId: approved?.approval.id,
        entryId: entry.id,
        complete: once(async () => {
          await this.record.append(chain, { type: 'action.completed', ...followUp, ref: entry.id });
        }),
        fail: async (error: unknown) => {
          if (settled) return;
          settled = true;
          await this.record.append(chain, { type: 'action.failed', ...followUp, ref: entry.id, error: errorText(error) });
        },
        release: once(async () => {
          await undo();
          await this.record.append(chain, { type: 'action.released', ...followUp, ref: entry.id });
        }),
      });
      return allowed;
    }
    throw new LeashError('conflict', 'The grant or the approval for this call kept changing. Nothing was carried out.');
  }

  /**
   * Checks an action and, if it is allowed, runs the handler and records how
   * it ended. This is the call to build on.
   *
   * The handler runs only when the answer is `allowed`. If it throws, the
   * failure is recorded and the error is thrown on to you. Otherwise the
   * result is `{ status: 'done', value }` with what the handler returned.
   */
  async run<T>(request: ActionRequest, handler: (allowed: Allowed) => T | Promise<T>, options: RunOptions<T> = {}): Promise<RunResult<T>> {
    const decision = await this.authorize(request);
    if (decision.status !== 'allowed') return decision;
    let value: T;
    try {
      value = await handler(decision);
    } catch (error) {
      await this.#quietly(() => decision.fail(error), 'recording a failed action');
      throw error;
    }
    let outcome: Outcome = 'completed';
    if (options.outcome !== undefined) {
      try {
        outcome = options.outcome(value);
      } catch (error) {
        this.#ctx.onError(error, 'outcome');
      }
    }
    // The action has happened. A problem with writing down how it ended must not lose its result.
    if (outcome === 'incomplete') {
      await this.#quietly(() => decision.release(), 'recording a released action');
    } else if (outcome === 'completed') {
      await this.#quietly(() => decision.complete(), 'recording a completed action');
    } else {
      // A reason is text, or an error. Anything else says nothing, and is not written down as if it did.
      const said = typeof outcome === 'object' && outcome !== null ? (outcome as { failed?: unknown }).failed : undefined;
      const why = (typeof said === 'string' && said !== '') || said instanceof Error ? said : 'the action failed';
      await this.#quietly(() => decision.fail(why), 'recording a failed action');
    }
    return { status: 'done', value, decision };
  }

  /**
   * Hands a problem to the `onError` function. For code that builds on the kit.
   * @internal
   */
  reportError(error: unknown, context: string): void {
    this.#ctx.onError(error, context);
  }

  async #quietly(work: () => Promise<void>, context: string): Promise<void> {
    try {
      await work();
    } catch (error) {
      this.#ctx.onError(error, context);
    }
  }

  async #readCall(action: string, request: ActionRequest, who: Partial<EntryFields>): Promise<Call> {
    const definition = this.#actions.get(action);
    // No input, however it is spelled, is the empty input: the same call in every language.
    const input = toJson(request.input === undefined || request.input === null ? {} : request.input);
    let args: JsonObject;
    if (definition?.args === undefined) {
      args = isObject(input) ? input : {};
    } else {
      const readArgs = definition.args;
      const mapped = toJson(await ask('args', () => readArgs(request.input, request.principal)));
      if (!isObject(mapped)) throw new NotJsonError('the action\'s "args" function must return a JSON object');
      args = mapped;
    }
    const digest = callDigest(action, input, args);
    const hasArgs = definition?.args !== undefined;
    // What the kit keeps of the input, in the record and in approval requests, is what `redact` leaves of it.
    // The function is handed a copy: whatever it does to it, the rules judge the call as it was sent.
    const redact = definition?.redact;
    const kept = this.#bounded(redact === undefined ? input : toJson(await ask('redact', () => redact(toJson(input)))));
    const keptArgs = hasArgs ? (this.#bounded(args) as JsonObject) : undefined;
    let summary: string | undefined;
    if (definition?.describe !== undefined) {
      try {
        const text = await definition.describe(request.input, toJson(args) as JsonObject);
        if (typeof text === 'string') summary = text.toWellFormed();
      } catch (error) {
        // The summary only helps the person who decides. Without it they still see the action and its input.
        this.#ctx.onError(error, 'describe');
      }
    }
    return {
      input,
      args,
      digest,
      summary: summary === undefined ? undefined : [...summary].slice(0, 500).join(''),
      shown: { input: kept, args: keptArgs },
      entry: compact({ ...who, inputDigest: digest, input: kept, args: keptArgs }),
    };
  }

  /** The value itself, or a short note in its place when it is too large to keep. */
  #bounded(value: Json): Json {
    const bytes = Buffer.byteLength(canonicalize(value), 'utf8');
    return bytes <= this.#maxStoredInputBytes ? value : { _omitted: 'too large to keep', bytes };
  }

  #grantRefusal(grant: Grant | undefined, agentId: string, userId: string, now: string): { code: DenyCode; message: string } | undefined {
    if (grant === undefined) {
      return { code: 'no_grant', message: `Agent "${agentId}" has no grant to act for user "${userId}".` };
    }
    if (grant.status === 'revoked') {
      return { code: 'grant_revoked', message: `The grant of agent "${agentId}" was revoked.` };
    }
    if (grant.status === 'suspended') {
      return { code: 'grant_suspended', message: `The grant of agent "${agentId}" is suspended.` };
    }
    if (grant.expiresAt !== undefined && grant.expiresAt <= now) {
      return { code: 'grant_expired', message: `The grant of agent "${agentId}" expired on ${grant.expiresAt}.` };
    }
    return undefined;
  }

  async #counters(grantId: string) {
    return readCounters((await this.#ctx.store.get(keys.usage(grantId)))?.value);
  }

  /** Adds the charges to the grant's totals, all or none. Returns the limit that is in the way, if one is. */
  async #reserve(grant: Grant, charges: readonly Charge[]): Promise<{ charge: Charge; used: bigint } | undefined> {
    if (charges.length === 0) return undefined;
    const key = keys.usage(grant.id);
    const live = new Set(grant.limits.map(limitId));
    for (let attempt = 0; attempt < RETRIES * 5; attempt++) {
      const item = await this.#ctx.store.get(key);
      const counters = readCounters(item?.value);
      const exceeded = firstExceeded(counters, charges);
      if (exceeded !== undefined) return exceeded;
      const next = { v: 1, counters: addCharges(counters, charges, live) };
      if (await this.#ctx.store.put(key, next, item?.version ?? 0)) return undefined;
    }
    throw new LeashError('conflict', 'The usage of the grant kept changing. Nothing was carried out.');
  }

  /** Takes the charges back off the grant's totals. */
  async #release(grantId: string, charges: readonly Charge[]): Promise<void> {
    if (charges.length === 0) return;
    const key = keys.usage(grantId);
    for (let attempt = 0; attempt < RETRIES * 5; attempt++) {
      const item = await this.#ctx.store.get(key);
      if (item === undefined) return;
      const next = { v: 1, counters: subtractCharges(readCounters(item.value), charges) };
      if (await this.#ctx.store.put(key, next, item.version)) return;
    }
    throw new LeashError('conflict', 'The usage of the grant kept changing while a call gave its share back.');
  }
}
