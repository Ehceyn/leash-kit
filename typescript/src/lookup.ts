import { LeashError } from './errors.js';
import { isObject } from './canonical.js';
import { checkLimits, checkRules } from './policy.js';
import type { Store, StoredItem } from './store.js';
import type { Approval, ApprovalStatus, Grant, GrantStatus } from './types.js';
import { isIsoTime, keys } from './util.js';

const GRANT_STATUSES: readonly GrantStatus[] = ['active', 'suspended', 'revoked'];
const APPROVAL_STATUSES: readonly ApprovalStatus[] = ['pending', 'approved', 'rejected', 'cancelled', 'expired', 'used'];

/** Reads a stored grant. Throws if the store returned something that is not one. */
export function readGrant(value: unknown): Grant {
  if (
    !isObject(value) ||
    value.v !== 1 ||
    typeof value.id !== 'string' ||
    typeof value.agentId !== 'string' ||
    typeof value.userId !== 'string' ||
    !Array.isArray(value.rules) ||
    !Array.isArray(value.limits) ||
    !GRANT_STATUSES.includes(value.status as GrantStatus) ||
    !(value.expiresAt === undefined || isIsoTime(value.expiresAt))
  ) {
    throw new LeashError('store', 'a stored grant is not in the expected form');
  }
  // The rules and limits decide what an agent may do. They are checked again as they are read,
  // so that a stored rule the kit would never have written is refused and never half understood.
  try {
    return { ...(value as unknown as Grant), rules: checkRules(value.rules), limits: checkLimits(value.limits) };
  } catch (error) {
    if (error instanceof LeashError) throw new LeashError('store', 'a stored grant is not in the expected form');
    throw error;
  }
}

/** Reads a stored approval request. Throws if the store returned something that is not one. */
export function readApproval(value: unknown): Approval {
  if (
    !isObject(value) ||
    value.v !== 1 ||
    typeof value.id !== 'string' ||
    typeof value.grantId !== 'string' ||
    typeof value.agentId !== 'string' ||
    typeof value.inputDigest !== 'string' ||
    !APPROVAL_STATUSES.includes(value.status as ApprovalStatus) ||
    !isIsoTime(value.expiresAt)
  ) {
    throw new LeashError('store', 'a stored approval request is not in the expected form');
  }
  return value as unknown as Approval;
}

async function follow(store: Store, pointerKey: string): Promise<StoredItem | undefined> {
  const pointer = await store.get(pointerKey);
  if (pointer === undefined) return undefined;
  if (typeof pointer.value.key !== 'string') throw new LeashError('store', 'a stored pointer is not in the expected form');
  return store.get(pointer.value.key);
}

/** Finds a grant by its id. `undefined` when there is none, or when it has since been replaced by a newer grant. */
export async function loadGrant(store: Store, id: string): Promise<{ item: StoredItem; grant: Grant } | undefined> {
  const item = await follow(store, keys.grantId(id));
  if (item === undefined) return undefined;
  const grant = readGrant(item.value);
  return grant.id === id ? { item, grant } : undefined;
}

/** Finds an approval request by its id. `undefined` when there is none, or when a newer request for the same call replaced it. */
export async function loadApproval(store: Store, id: string): Promise<{ item: StoredItem; approval: Approval } | undefined> {
  const item = await follow(store, keys.approvalId(id));
  if (item === undefined) return undefined;
  const approval = readApproval(item.value);
  return approval.id === id ? { item, approval } : undefined;
}
