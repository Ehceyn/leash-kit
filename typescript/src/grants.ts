/**
 * Grants: a customer's permission for one agent to act for one person, with
 * rules and limits. Creating, changing, pausing and revoking them.
 *
 * An agent holds at most one live grant per person (and tenant). Revoking it
 * is the off switch: the agent's very next call is refused, and nothing about
 * the person's own account changes.
 */
import type { Approvals } from './approvals.js';
import { canonicalize, microsToNumber, toMicros } from './canonical.js';
import { RETRIES, discard, type Context } from './context.js';
import { LeashError } from './errors.js';
import { describeLimit, limitId, readCounters, usedIn } from './limits.js';
import { loadGrant, readGrant } from './lookup.js';
import { checkLimits, checkRules } from './policy.js';
import type { EntryFields } from './record.js';
import type { Grant, GrantInput, GrantPatch, GrantStatus, JsonObject, LimitUsage, Principal } from './types.js';
import { checkId, checkPrincipal, compact, keys, readTime, windowKey } from './util.js';

export interface CreateOptions {
  /** The person who gives the grant. Left out, it is the person the agent will act for. */
  by?: string;
  /** Accept rules that name actions the product has not defined. */
  allowUnknownActions?: boolean;
}

export interface UpdateOptions {
  /** The person who makes the change. */
  by: string;
  allowUnknownActions?: boolean;
}

export interface StatusOptions {
  /** The person who does this. */
  by: string;
  /** Why, for the record. */
  reason?: string;
}

export interface GrantQuery {
  tenantId?: string;
  agentId?: string;
  userId?: string;
  status?: GrantStatus;
}

function checkText(value: unknown, what: string, max: number): string | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== 'string' || !value.isWellFormed() || [...value].length > max) {
    throw new LeashError('invalid_request', `${what} must be a string of at most ${max} characters`);
  }
  return value;
}

function isLive(grant: Grant, now: string): boolean {
  return grant.status !== 'revoked' && !(grant.expiresAt !== undefined && grant.expiresAt <= now);
}

/** What a grant permits, for the record: enough to tell later what the agent was allowed at the time. */
function snapshot(grant: Grant): JsonObject {
  return compact({
    label: grant.label,
    rules: grant.rules,
    limits: grant.limits,
    expiresAt: grant.expiresAt,
  }) as unknown as JsonObject;
}

function entryFor(grant: Grant): Partial<EntryFields> {
  return { agent: grant.agentId, user: grant.userId, tenant: grant.tenantId, grant: grant.id };
}

export class Grants {
  readonly #ctx: Context;
  readonly #approvals: Approvals;

  /** @internal */
  constructor(ctx: Context, approvals: Approvals) {
    this.#ctx = ctx;
    this.#approvals = approvals;
  }

  /**
   * Gives an agent a grant. Fails with `grant_exists` if the agent already
   * holds a live grant for this person: change that one, or revoke it first.
   */
  async create(input: GrantInput, options: CreateOptions = {}): Promise<Grant> {
    if (typeof input !== 'object' || input === null) throw new LeashError('invalid_request', 'a grant must be an object');
    const { store, log } = this.#ctx;
    const principal = checkPrincipal({ agentId: input.agentId, userId: input.userId, tenantId: input.tenantId } as Principal);
    const known = options.allowUnknownActions ? undefined : this.#ctx.knownActions();
    const rules = checkRules(input.rules, known === undefined ? {} : { knownActions: known });
    const limits = checkLimits(input.limits, known === undefined ? {} : { knownActions: known });
    const label = checkText(input.label, 'label', 200);
    const by = options.by === undefined ? principal.userId : checkId(options.by, 'by');
    const now = this.#ctx.now();
    const expiresAt = this.#expiry(input.expiresAt, now);
    const key = keys.grant(principal);

    for (let attempt = 0; attempt < RETRIES; attempt++) {
      const existing = await store.get(key);
      const old = existing === undefined ? undefined : readGrant(existing.value);
      if (old !== undefined && isLive(old, now)) {
        throw new LeashError(
          'grant_exists',
          `Agent "${principal.agentId}" already has a grant for user "${principal.userId}" (${old.id}). Change that grant, or revoke it first.`,
        );
      }
      const grant: Grant = compact({
        v: 1 as const,
        id: this.#ctx.newId('gr_'),
        agentId: principal.agentId,
        userId: principal.userId,
        tenantId: principal.tenantId,
        label,
        rules,
        limits,
        status: 'active' as const,
        expiresAt,
        createdAt: now,
        createdBy: by,
        updatedAt: now,
      });
      const idKey = keys.grantId(grant.id);
      if (!(await store.put(idKey, { key }, 0))) continue;
      if (!(await store.put(key, grant as unknown as JsonObject, existing?.version ?? 0))) {
        await discard(store, idKey);
        continue;
      }
      try {
        await log.append(principal.tenantId ?? '', { type: 'grant.created', ...entryFor(grant), by, detail: snapshot(grant) });
      } catch (error) {
        // A grant that is not on record must not exist.
        await this.#putBack(key, grant, old);
        await discard(store, idKey);
        throw error;
      }
      if (old !== undefined) {
        // The old grant is gone for good. Clear what belonged to it.
        try {
          if (old.status !== 'revoked') await this.#approvals.cancelForGrant(old, by);
          await discard(store, keys.grantId(old.id));
          await discard(store, keys.usage(old.id));
        } catch (error) {
          this.#ctx.onError(error, 'clearing up after a replaced grant');
        }
      }
      return grant;
    }
    throw new LeashError('conflict', 'The grant kept changing while it was being created. Try again.');
  }

  /** The grant with this id, or `undefined`. */
  async get(id: string): Promise<Grant | undefined> {
    return (await loadGrant(this.#ctx.store, checkId(id, 'id')))?.grant;
  }

  /** The grant an agent holds for a person, in whatever state it is, or `undefined`. */
  async find(principal: Principal): Promise<Grant | undefined> {
    const item = await this.#ctx.store.get(keys.grant(checkPrincipal(principal)));
    return item === undefined ? undefined : readGrant(item.value);
  }

  /** Grants, oldest first. Without a filter: all of them. */
  async list(query: GrantQuery = {}): Promise<Grant[]> {
    let prefix = keys.allGrants;
    if (query.tenantId !== undefined) {
      const tenantId = checkId(query.tenantId, 'tenantId');
      prefix = query.agentId === undefined ? keys.grantsOfTenant(tenantId) : keys.grantsOfAgent(tenantId, query.agentId);
    }
    const grants = (await this.#ctx.store.list(prefix))
      .map((item) => readGrant(item.value))
      .filter(
        (grant) =>
          (query.agentId === undefined || grant.agentId === query.agentId) &&
          (query.userId === undefined || grant.userId === query.userId) &&
          (query.status === undefined || grant.status === query.status),
      );
    return grants.sort((a, b) => (a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : a.id < b.id ? -1 : 1));
  }

  /** Changes a grant's rules, limits, label or expiry. What has been used of the limits so far is kept. */
  async update(id: string, patch: GrantPatch, options: UpdateOptions): Promise<Grant> {
    checkId(id, 'id');
    if (typeof patch !== 'object' || patch === null) throw new LeashError('invalid_request', 'the changes must be an object');
    const by = checkId(options?.by, 'by');
    const { store, log } = this.#ctx;
    const known = options.allowUnknownActions ? undefined : this.#ctx.knownActions();
    const check = known === undefined ? {} : { knownActions: known };
    const rules = patch.rules === undefined ? undefined : checkRules(patch.rules, check);
    const limits = patch.limits === undefined ? undefined : checkLimits(patch.limits, check);
    const label = checkText(patch.label, 'label', 200);

    for (let attempt = 0; attempt < RETRIES; attempt++) {
      const found = await loadGrant(store, id);
      if (found === undefined) throw new LeashError('not_found', `There is no grant ${id}.`);
      const { grant, item } = found;
      if (grant.status === 'revoked') {
        throw new LeashError('wrong_state', `Grant ${id} is revoked and cannot be changed. Create a new grant instead.`);
      }
      const now = this.#ctx.now();
      const next: Grant = { ...grant, updatedAt: now };
      if (rules !== undefined) next.rules = rules;
      if (limits !== undefined) next.limits = limits;
      if (patch.label === null) delete next.label;
      else if (label !== undefined) next.label = label;
      if (patch.expiresAt === null) delete next.expiresAt;
      else if (patch.expiresAt !== undefined) next.expiresAt = this.#expiry(patch.expiresAt, now) as string;
      if (!(await store.put(item.key, next as unknown as JsonObject, item.version))) continue;
      try {
        await log.append(grant.tenantId ?? '', { type: 'grant.updated', ...entryFor(next), by, detail: snapshot(next) });
      } catch (error) {
        // A change that is not on record must not count.
        await this.#putBack(item.key, next, grant);
        throw error;
      }
      return next;
    }
    throw new LeashError('conflict', `Grant ${id} kept changing while it was being updated. Try again.`);
  }

  /** Pauses a grant. Every call is refused until it is resumed. */
  suspend(id: string, options: StatusOptions): Promise<Grant> {
    return this.#setStatus(id, 'suspended', options);
  }

  /** Lets a suspended grant work again. */
  resume(id: string, options: StatusOptions): Promise<Grant> {
    return this.#setStatus(id, 'active', options);
  }

  /**
   * The off switch. The agent's next call is refused, open approval requests
   * are cancelled, and the grant cannot be brought back. The person's own
   * account is not touched. A call that was already let through is not
   * stopped.
   */
  revoke(id: string, options: StatusOptions): Promise<Grant> {
    return this.#setStatus(id, 'revoked', options);
  }

  /** Revokes every grant an agent holds, in one tenant or in all of them. Returns the grants that were revoked. */
  async revokeAgent(agentId: string, options: StatusOptions & { tenantId?: string }): Promise<Grant[]> {
    checkId(agentId, 'agentId');
    checkId(options?.by, 'by');
    const query: GrantQuery = { agentId };
    if (options.tenantId !== undefined) query.tenantId = options.tenantId;
    const revoked: Grant[] = [];
    for (const grant of await this.list(query)) {
      if (grant.status !== 'revoked') revoked.push(await this.revoke(grant.id, options));
    }
    return revoked;
  }

  /** How much of each limit the grant has used in the current period. */
  async usage(id: string): Promise<LimitUsage[]> {
    const found = await loadGrant(this.#ctx.store, checkId(id, 'id'));
    if (found === undefined) throw new LeashError('not_found', `There is no grant ${id}.`);
    const counters = readCounters((await this.#ctx.store.get(keys.usage(id)))?.value);
    const now = this.#ctx.now();
    return found.grant.limits.map((limit, index) => {
      const used = usedIn(counters, { id: limitId(limit), window: windowKey(limit.per, now) });
      const max = toMicros(limit.max) ?? 0n;
      return {
        limit: index + 1,
        description: describeLimit(limit),
        window: windowKey(limit.per, now),
        used: microsToNumber(used),
        max: limit.max,
        remaining: microsToNumber(max > used ? max - used : 0n),
      };
    });
  }

  async #setStatus(id: string, to: GrantStatus, options: StatusOptions): Promise<Grant> {
    checkId(id, 'id');
    const by = checkId(options?.by, 'by');
    const reason = checkText(options.reason, 'reason', 500);
    const { store, log } = this.#ctx;
    for (let attempt = 0; attempt < RETRIES; attempt++) {
      const found = await loadGrant(store, id);
      if (found === undefined) throw new LeashError('not_found', `There is no grant ${id}.`);
      const { grant, item } = found;
      if (grant.status === to) return grant;
      if (grant.status === 'revoked') {
        throw new LeashError('wrong_state', `Grant ${id} is revoked. That cannot be undone; create a new grant instead.`);
      }
      const now = this.#ctx.now();
      const { statusAt: _at, statusBy: _by, statusReason: _reason, ...rest } = grant;
      const next: Grant = compact({ ...rest, status: to, statusAt: now, statusBy: by, statusReason: reason, updatedAt: now });
      if (!(await store.put(item.key, next as unknown as JsonObject, item.version))) continue;

      const type = to === 'revoked' ? 'grant.revoked' : to === 'suspended' ? 'grant.suspended' : 'grant.resumed';
      let failure: unknown;
      try {
        await log.append(grant.tenantId ?? '', { type, ...entryFor(next), by, note: reason });
      } catch (error) {
        failure = error;
        // Stopping an agent must hold even if the record cannot be written. Starting it again must not.
        if (to === 'active') await this.#putBack(item.key, next, grant);
      }
      if (to === 'revoked') {
        try {
          await this.#approvals.cancelForGrant(next, by);
        } catch (error) {
          failure ??= error;
        }
      }
      if (failure !== undefined) throw failure;
      return next;
    }
    throw new LeashError('conflict', `Grant ${id} kept changing. Try again.`);
  }

  #expiry(value: Date | string | null | undefined, now: string): string | undefined {
    if (value === undefined || value === null) return undefined;
    const expiresAt = readTime(value, 'expiresAt');
    if (expiresAt <= now) throw new LeashError('invalid_grant', 'expiresAt: must be in the future');
    return expiresAt;
  }

  /**
   * Undoes a write that could not be recorded: puts the earlier grant back, or
   * removes the new one, as long as what is stored is still what was written.
   */
  async #putBack(key: string, written: Grant, earlier: Grant | undefined): Promise<void> {
    try {
      const mine = canonicalize(written as unknown as JsonObject);
      for (let attempt = 0; attempt < 3; attempt++) {
        const item = await this.#ctx.store.get(key);
        if (item === undefined || canonicalize(item.value) !== mine) return;
        const done =
          earlier === undefined
            ? await this.#ctx.store.delete(key, item.version)
            : await this.#ctx.store.put(key, earlier as unknown as JsonObject, item.version);
        if (done) return;
      }
    } catch (error) {
      this.#ctx.onError(error, 'grant rollback');
    }
  }
}
