/**
 * Approval requests: a risky call waits here until a person says yes or no.
 *
 * A request belongs to one exact call (the action, its input and what the
 * rules saw). An approval can be spent once, on that call only, and only
 * until it expires.
 */
import { LeashError } from './errors.js';
import { RETRIES, discard, type Context } from './context.js';
import { loadApproval, loadGrant, readApproval } from './lookup.js';
import type { EntryFields } from './record.js';
import type { StoredItem } from './store.js';
import type { Approval, ApprovalStatus, Grant, Json, JsonObject } from './types.js';
import { addSeconds, checkId, compact, keys } from './util.js';

export interface DecideOptions {
  /** The person who decides. Must not be the agent. */
  by: string;
  /** A sentence for the record. */
  note?: string;
}

export interface ApprovalQuery {
  tenantId?: string;
  grantId?: string;
  status?: ApprovalStatus;
}

/** A call that needs approval, as the guard hands it over. */
export interface CallForApproval {
  grant: Grant;
  action: string;
  input: Json;
  args: JsonObject | undefined;
  digest: string;
  rule: number;
  reason: string;
  summary: string | undefined;
  /** What goes into record entries about this call: who, what, and the input as it may be recorded. */
  entry: Partial<EntryFields>;
}

export type ApprovalState =
  | { status: 'pending'; approval: Approval }
  | { status: 'rejected'; approval: Approval }
  /** The grant was revoked, and the request with it. */
  | { status: 'cancelled' }
  /** `waited` says whether time passed while waiting for the decision. */
  | { status: 'approved'; approval: Approval; key: string; version: number; waited: boolean };

const NOTE_MAX = 500;

/** Oldest first. The store hands items over in any order; what is done with them must not depend on it. */
function oldestFirst<T extends { approval: Approval }>(found: T[]): T[] {
  const order = (a: Approval, b: Approval) =>
    a.requestedAt < b.requestedAt ? -1 : a.requestedAt > b.requestedAt ? 1 : a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  return found.sort((a, b) => order(a.approval, b.approval));
}

function checkNote(note: unknown): string | undefined {
  if (note === undefined || note === null) return undefined;
  if (typeof note !== 'string' || !note.isWellFormed() || [...note].length > NOTE_MAX) {
    throw new LeashError('invalid_request', `note must be a string of at most ${NOTE_MAX} characters`);
  }
  return note;
}

export class Approvals {
  readonly #ctx: Context;
  readonly #waiters = new Map<string, Set<() => void>>();

  /** @internal */
  constructor(ctx: Context) {
    this.#ctx = ctx;
  }

  /** The request with this id, or `undefined`. */
  async get(id: string): Promise<Approval | undefined> {
    const found = await loadApproval(this.#ctx.store, checkId(id, 'id'));
    if (found === undefined) return undefined;
    return this.#settle(found.item, found.approval);
  }

  /**
   * Requests, oldest first. Without a filter: all of them.
   *
   * Listing also tidies up: requests that ran out of time are marked expired,
   * and requests that expired long ago are removed. What happened to them
   * stays in the record.
   */
  async list(query: ApprovalQuery = {}): Promise<Approval[]> {
    const store = this.#ctx.store;
    let prefix = keys.allApprovals;
    if (query.grantId !== undefined) {
      const found = await loadGrant(store, checkId(query.grantId, 'grantId'));
      if (found === undefined) return [];
      prefix = keys.approvalsOfGrant(found.grant.tenantId, found.grant.id);
    } else if (query.tenantId !== undefined) {
      prefix = keys.approvalsOfTenant(checkId(query.tenantId, 'tenantId'));
    }
    const now = this.#ctx.now();
    const removeBefore = addSeconds(now, -this.#ctx.approvalTtlSeconds);
    const result: Approval[] = [];
    const found = (await store.list(prefix)).map((item) => ({ item, approval: readApproval(item.value) }));
    for (const { item, approval: stored } of oldestFirst(found)) {
      const approval = await this.#settle(item, stored);
      if (approval.expiresAt < removeBefore) {
        await discard(store, item.key);
        await discard(store, keys.approvalId(approval.id));
        continue;
      }
      if (query.status === undefined || approval.status === query.status) result.push(approval);
    }
    return result;
  }

  /** Says yes to a request. The agent's next identical call is then carried out, once. */
  approve(id: string, options: DecideOptions): Promise<Approval> {
    return this.#decide(id, 'approved', options);
  }

  /** Says no to a request. The agent's next identical call is refused. */
  reject(id: string, options: DecideOptions): Promise<Approval> {
    return this.#decide(id, 'rejected', options);
  }

  async #decide(id: string, to: 'approved' | 'rejected', options: DecideOptions): Promise<Approval> {
    checkId(id, 'id');
    const by = checkId(options?.by, 'by');
    const note = checkNote(options.note);
    const { store, log } = this.#ctx;
    for (let attempt = 0; attempt < RETRIES; attempt++) {
      const found = await loadApproval(store, id);
      if (found === undefined) throw new LeashError('not_found', `There is no approval request ${id}.`);
      const approval = await this.#settle(found.item, found.approval);
      if (approval.status !== 'pending') {
        throw new LeashError('wrong_state', `Request ${id} cannot be decided: it is already ${approval.status}.`);
      }
      if (by === approval.agentId) {
        throw new LeashError('invalid_request', 'An agent cannot decide its own request. "by" must name a person.');
      }
      if (to === 'approved') {
        const grant = await loadGrant(store, approval.grantId);
        if (grant === undefined || grant.grant.status === 'revoked') {
          await this.#cancel(found.item, approval, by, 'The grant was revoked.');
          throw new LeashError('wrong_state', `Request ${id} cannot be approved: the grant it belongs to was revoked.`);
        }
      }
      const decided: Approval = compact({ ...approval, status: to, decidedAt: this.#ctx.now(), decidedBy: by, note });
      if (!(await store.put(found.item.key, decided as unknown as JsonObject, found.item.version))) continue;
      try {
        await log.append(approval.tenantId ?? '', {
          type: to === 'approved' ? 'approval.approved' : 'approval.rejected',
          ...this.#entry(approval),
          by,
          note,
        });
      } catch (error) {
        // A yes that is not on record must not count. Put the request back as it was.
        if (to === 'approved') await this.#replace(found.item.key, id, 'approved', approval);
        throw error;
      }
      this.#wake(id);
      return decided;
    }
    throw new LeashError('conflict', `Request ${id} kept changing while it was being decided. Try again.`);
  }

  /** Marks a request as expired if its time has run out. Returns the request as it now is. */
  async #settle(item: StoredItem, approval: Approval): Promise<Approval> {
    if ((approval.status !== 'pending' && approval.status !== 'approved') || this.#ctx.now() < approval.expiresAt) {
      return approval;
    }
    const expired: Approval = { ...approval, status: 'expired' };
    if (await this.#ctx.store.put(item.key, expired as unknown as JsonObject, item.version)) {
      await this.#ctx.log.append(approval.tenantId ?? '', { type: 'approval.expired', ...this.#entry(approval) });
      this.#wake(approval.id);
      return expired;
    }
    // Someone else changed the request at the same moment. Answer with what is stored now.
    const again = await this.#ctx.store.get(item.key);
    const stored = again === undefined ? undefined : readApproval(again.value);
    return stored !== undefined && stored.id === approval.id ? stored : expired;
  }

  async #cancel(item: StoredItem, approval: Approval, by: string | undefined, note: string): Promise<boolean> {
    const cancelled: Approval = { ...approval, status: 'cancelled' };
    if (!(await this.#ctx.store.put(item.key, cancelled as unknown as JsonObject, item.version))) return false;
    await this.#ctx.log.append(approval.tenantId ?? '', { type: 'approval.cancelled', ...this.#entry(approval), by, note });
    this.#wake(approval.id);
    return true;
  }

  /** Puts a request back to an earlier state, if it is still the same request in the state we left it in. */
  async #replace(key: string, id: string, from: ApprovalStatus, to: Approval): Promise<void> {
    try {
      for (let attempt = 0; attempt < 3; attempt++) {
        const item = await this.#ctx.store.get(key);
        if (item === undefined) return;
        const current = readApproval(item.value);
        if (current.id !== id || current.status !== from) return;
        if (await this.#ctx.store.put(key, to as unknown as JsonObject, item.version)) return;
      }
    } catch (error) {
      this.#ctx.onError(error, 'approval rollback');
    }
  }

  #entry(approval: Approval): Partial<EntryFields> {
    return {
      agent: approval.agentId,
      user: approval.userId,
      tenant: approval.tenantId,
      grant: approval.grantId,
      action: approval.action,
      inputDigest: approval.inputDigest,
      approval: approval.id,
    };
  }

  // ------------------------------------------------ used by the guard

  /**
   * Finds where a call stands: waiting, refused, or approved and ready to be
   * spent. Makes a new request when there is none that still counts.
   * @internal
   */
  async forCall(call: CallForApproval, wait: { ms: number; signal: AbortSignal | undefined }): Promise<ApprovalState> {
    const { store, log } = this.#ctx;
    const { grant } = call;
    const key = keys.approval(grant.tenantId, grant.id, call.digest);
    const deadline = Date.now() + Math.max(0, wait.ms);
    let waited = false;
    let conflicts = 0;
    const conflict = () => {
      if (++conflicts >= RETRIES) throw new LeashError('conflict', 'The approval request kept changing. Nothing was carried out.');
    };
    for (;;) {
      const item = await store.get(key);
      let current: Approval | undefined;
      if (item !== undefined) {
        const stored = readApproval(item.value);
        current = await this.#settle(item, stored);
        if (current !== stored) {
          // The request had run out of time and was just marked so. Look again, to work from what is stored now.
          conflict();
          continue;
        }
      }
      // A cancelled request means the grant was revoked. Do not open a new one for a grant that is gone.
      if (current?.status === 'cancelled' && (await this.#standingGrant(grant.id)) === undefined) {
        return { status: 'cancelled' };
      }
      const now = this.#ctx.now();
      const spent =
        current === undefined ||
        current.status === 'used' ||
        current.status === 'expired' ||
        current.status === 'cancelled' ||
        (current.status === 'rejected' && now >= current.expiresAt);

      if (current !== undefined && !spent && current.status === 'rejected') {
        return { status: 'rejected', approval: current };
      }
      if (current !== undefined && !spent && current.status === 'approved') {
        return { status: 'approved', approval: current, key, version: (item as StoredItem).version, waited };
      }
      if (spent) {
        const approval: Approval = compact({
          v: 1 as const,
          id: this.#ctx.newId('ap_'),
          grantId: grant.id,
          agentId: grant.agentId,
          userId: grant.userId,
          tenantId: grant.tenantId,
          action: call.action,
          input: call.input,
          args: call.args,
          inputDigest: call.digest,
          summary: call.summary,
          rule: call.rule,
          reason: call.reason,
          status: 'pending' as const,
          requestedAt: now,
          expiresAt: addSeconds(now, this.#ctx.approvalTtlSeconds),
        });
        // The pointer from the id goes in first: a pointer to nothing is harmless, a request nobody can find is not.
        const idKey = keys.approvalId(approval.id);
        if (!(await store.put(idKey, { key }, 0))) {
          conflict();
          continue;
        }
        if (!(await store.put(key, approval as unknown as JsonObject, item?.version ?? 0))) {
          // Someone else changed the request for this call first. Take ours back and look again.
          await discard(store, idKey);
          conflict();
          continue;
        }
        if (current !== undefined) await discard(store, keys.approvalId(current.id));
        try {
          await log.append(grant.tenantId ?? '', {
            type: 'approval.requested',
            ...call.entry,
            grant: grant.id,
            approval: approval.id,
            reason: { code: 'approval_required', message: call.reason, rule: call.rule },
            detail: compact({ summary: call.summary, expiresAt: approval.expiresAt }) as unknown as JsonObject,
          });
        } catch (error) {
          // A request that is not on record must not exist.
          await discard(store, key);
          await discard(store, idKey);
          throw error;
        }
        // The grant may have been revoked while the request was being made, after the
        // revoking had already cancelled the requests it could see. Then this one goes too.
        if ((await this.#standingGrant(grant.id)) === undefined) {
          const mine = await store.get(key);
          if (mine !== undefined) {
            const stored = readApproval(mine.value);
            if (stored.id === approval.id && stored.status === 'pending') {
              const gone = await loadGrant(store, grant.id);
              await this.#cancel(mine, stored, gone?.grant.statusBy, 'The grant was revoked.');
            }
          }
          return { status: 'cancelled' };
        }
        if (this.#ctx.notify !== undefined) {
          try {
            await this.#ctx.notify(approval);
          } catch (error) {
            this.#ctx.onError(error, 'notify');
          }
        }
        current = approval;
      }

      // Waiting for a person.
      const pending = current as Approval;
      const remaining = deadline - Date.now();
      if (remaining <= 0 || wait.signal?.aborted) return { status: 'pending', approval: pending };
      await this.#pause(pending.id, Math.min(remaining, this.#ctx.approvalPollMs), wait.signal);
      waited = true;
    }
  }

  /** The grant with this id, unless it was revoked or replaced. */
  async #standingGrant(id: string): Promise<Grant | undefined> {
    const found = await loadGrant(this.#ctx.store, id);
    return found === undefined || found.grant.status === 'revoked' ? undefined : found.grant;
  }

  /**
   * Spends an approval. Answers false if it was spent, or changed, in the meantime.
   * @internal
   */
  async use(state: { approval: Approval; key: string; version: number }): Promise<boolean> {
    const used: Approval = { ...state.approval, status: 'used', usedAt: this.#ctx.now() };
    return this.#ctx.store.put(state.key, used as unknown as JsonObject, state.version);
  }

  /**
   * Gives a spent approval back, because the call it was spent on was not carried out.
   * @internal
   */
  async restore(state: { approval: Approval; key: string }): Promise<void> {
    await this.#replace(state.key, state.approval.id, 'used', state.approval);
  }

  /**
   * Cancels every request of a grant that is still open. Called when the grant is revoked.
   * @internal
   */
  async cancelForGrant(grant: Grant, by: string): Promise<void> {
    const items = await this.#ctx.store.list(keys.approvalsOfGrant(grant.tenantId, grant.id));
    for (const { item, approval } of oldestFirst(items.map((item) => ({ item, approval: readApproval(item.value) })))) {
      if (approval.status === 'pending' || approval.status === 'approved') {
        await this.#cancel(item, approval, by, 'The grant was revoked.');
      }
    }
  }

  #pause(id: string, ms: number, signal: AbortSignal | undefined): Promise<void> {
    return new Promise((resolve) => {
      const waiting = this.#waiters.get(id) ?? new Set();
      this.#waiters.set(id, waiting);
      const done = () => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', done);
        waiting.delete(done);
        if (waiting.size === 0 && this.#waiters.get(id) === waiting) this.#waiters.delete(id);
        resolve();
      };
      const timer = setTimeout(done, Math.max(1, ms));
      waiting.add(done);
      signal?.addEventListener('abort', done, { once: true });
      if (signal?.aborted) done();
    });
  }

  #wake(id: string): void {
    for (const done of [...(this.#waiters.get(id) ?? [])]) done();
  }
}
