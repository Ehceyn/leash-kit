/** Any value that JSON can hold. */
export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type JsonObject = { [key: string]: Json };

/** Who is calling: an agent, the person it acts for, and that person's account. */
export interface Principal {
  /** The agent. With OAuth this is the client id of the agent's application. */
  agentId: string;
  /** The person the agent acts for. With OAuth this is the token's subject. */
  userId: string;
  /** The customer account (organisation, workspace) the person belongs to, if the product has them. */
  tenantId?: string;
}

// ---------------------------------------------------------------- grants

/** What a rule does when it matches. `deny` beats `approve`, which beats `allow`. */
export type Effect = 'allow' | 'approve' | 'deny';

export type Operator = 'eq' | 'ne' | 'in' | 'nin' | 'lt' | 'lte' | 'gt' | 'gte' | 'exists';

/** A test on one argument of the call. */
export interface Condition {
  /** Which argument, as a path: `amount`, or `supplier.country` for a nested one. */
  arg: string;
  op: Operator;
  /**
   * What to compare with. `eq`/`ne`: a string, number or boolean. `in`/`nin`:
   * a list of strings or a list of numbers. `lt`/`lte`/`gt`/`gte`: a number.
   * `exists`: true or false.
   */
  value: string | number | boolean | string[] | number[];
}

/** A rule as you write it. */
export interface RuleInput {
  /** An action name, or several. `payments.*` covers every name that starts with `payments.`; `*` covers all. */
  action: string | string[];
  effect: Effect;
  /** Conditions on the arguments. The rule applies only when all of them hold. */
  when?: Condition[];
  /** A sentence for people. It is shown with refusals and approval requests this rule causes. */
  note?: string;
}

/** A rule as it is stored: `action` is always a list. */
export interface Rule {
  action: string[];
  effect: Effect;
  when?: Condition[];
  note?: string;
}

/** The time span a limit counts over. `grant` means the whole life of the grant. Spans follow the UTC clock. */
export type Period = 'minute' | 'hour' | 'day' | 'month' | 'grant';

/** A limit as you write it. */
export interface LimitInput {
  /** Which actions count towards the limit. Left out, every action counts. */
  action?: string | string[];
  /** The most that is allowed in one period. */
  max: number;
  per: Period;
  /**
   * Left out, the limit counts calls. Given, it adds up this argument instead
   * (for example `amount`), so that `max` caps a total value.
   */
  sum?: string;
  note?: string;
}

/** A limit as it is stored. */
export interface Limit {
  action: string[];
  max: number;
  per: Period;
  sum?: string;
  note?: string;
}

export type GrantStatus = 'active' | 'suspended' | 'revoked';

/** What you pass to create a grant. */
export interface GrantInput {
  agentId: string;
  userId: string;
  tenantId?: string;
  /** A name for people, such as "Bookkeeping assistant". */
  label?: string;
  rules: RuleInput[];
  limits?: LimitInput[];
  /** When the grant stops working by itself. A `Date`, or an ISO 8601 time with a time zone. */
  expiresAt?: Date | string;
}

/** What you may change on a grant. A field left out stays as it is. */
export interface GrantPatch {
  label?: string | null;
  rules?: RuleInput[];
  limits?: LimitInput[];
  expiresAt?: Date | string | null;
}

/** A customer's permission for one agent to act for one person, with limits. */
export interface Grant {
  v: 1;
  id: string;
  agentId: string;
  userId: string;
  tenantId?: string;
  label?: string;
  rules: Rule[];
  limits: Limit[];
  status: GrantStatus;
  expiresAt?: string;
  createdAt: string;
  createdBy: string;
  updatedAt: string;
  /** Who last suspended, resumed or revoked the grant, when, and why. */
  statusBy?: string;
  statusAt?: string;
  statusReason?: string;
}

/** How much of one limit has been used in the current period. */
export interface LimitUsage {
  /** The position of the limit in the grant, counting from 1. */
  limit: number;
  /** The limit in words, such as "at most 100 actions per day (UTC)". */
  description: string;
  /** The current period, such as `2026-12-11` for a daily limit. */
  window: string;
  used: number;
  max: number;
  remaining: number;
}

// ------------------------------------------------------------- approvals

export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'cancelled' | 'expired' | 'used';

/** A request for a person to approve one specific call. */
export interface Approval {
  v: 1;
  id: string;
  grantId: string;
  agentId: string;
  userId: string;
  tenantId?: string;
  action: string;
  /** The call's input, as the agent sent it, less what the action's `redact` took out. */
  input: Json;
  /** What the rules saw, when the action has an `args` function. */
  args?: JsonObject;
  /** A fingerprint of the action, the input and what the rules saw. The approval is good for this call only. */
  inputDigest: string;
  /** The action in words, from the action's `describe` function. */
  summary?: string;
  /** The position, counting from 1, of the rule that asked for approval. */
  rule: number;
  /** Why approval is needed, in words. */
  reason: string;
  status: ApprovalStatus;
  requestedAt: string;
  expiresAt: string;
  decidedAt?: string;
  decidedBy?: string;
  note?: string;
  usedAt?: string;
}

// ------------------------------------------------------------- decisions

export type DenyCode =
  | 'no_grant'
  | 'grant_revoked'
  | 'grant_suspended'
  | 'grant_expired'
  | 'rule_denied'
  | 'not_allowed'
  | 'limit_exceeded'
  | 'approval_rejected'
  | 'invalid_input';

/** One action an agent wants to carry out. */
export interface ActionRequest {
  principal: Principal;
  /** The action's name, such as `payments.create`. */
  action: string;
  /** The arguments of the call. Anything JSON can hold. */
  input?: unknown;
  /**
   * How long to wait for a person when the call needs approval, in milliseconds.
   * 0 (the default) answers "pending" at once.
   */
  waitForApprovalMs?: number;
  /** Stops the wait for approval early. */
  signal?: AbortSignal;
}

/** The call may go ahead. Report how it ended with exactly one of `complete`, `fail` or `release`. */
export interface Allowed {
  status: 'allowed';
  action: string;
  principal: Principal;
  grantId: string;
  /** The position, counting from 1, of the rule that let the call through. */
  rule: number;
  /** The approval request that was used up for this call, if the rule asked for one. */
  approvalId?: string;
  /** The id of the record entry that says the call was let through. */
  entryId: string;
  /** Record that the action was carried out. */
  complete(): Promise<void>;
  /** Record that the action was attempted and failed. */
  fail(error: unknown): Promise<void>;
  /**
   * Record that the action was not carried out after all, and give back what
   * the call used: its share of the limits and its approval.
   */
  release(): Promise<void>;
}

/** The call was refused. Nothing was carried out. */
export interface Denied {
  status: 'denied';
  action: string;
  code: DenyCode;
  /** The refusal in words. Safe to show to the agent. */
  message: string;
  grantId?: string;
  /** The position, counting from 1, of the rule that refused the call. */
  rule?: number;
  /** The position, counting from 1, of the limit that was reached. */
  limit?: number;
}

/** The call is waiting for a person. Nothing was carried out. */
export interface Pending {
  status: 'pending';
  action: string;
  message: string;
  approval: Approval;
}

export type Decision = Allowed | Denied | Pending;

/** How a handler's return value should be recorded. */
export type Outcome = 'completed' | 'incomplete' | { failed: string };

export interface RunOptions<T> {
  /**
   * Reads the handler's return value. `completed` is the default. Answer
   * `incomplete` when the handler did not carry the action out (the call's
   * share of the limits and its approval are given back), or
   * `{ failed: "why" }` when it tried and failed.
   */
  outcome?: (value: T) => Outcome;
}

export type RunResult<T> = { status: 'done'; value: T; decision: Allowed } | Denied | Pending;

// ---------------------------------------------------------------- record

export type RecordType =
  | 'grant.created'
  | 'grant.updated'
  | 'grant.suspended'
  | 'grant.resumed'
  | 'grant.revoked'
  | 'approval.requested'
  | 'approval.approved'
  | 'approval.rejected'
  | 'approval.cancelled'
  | 'approval.expired'
  | 'action.denied'
  | 'action.allowed'
  | 'action.completed'
  | 'action.failed'
  | 'action.released';

/** One line of the record. See spec/record-format.md. */
export interface RecordEntry {
  v: 1;
  /** Which record this entry belongs to: the tenant id, or "" when the product has no tenants. */
  chain: string;
  /** The position in the record, counting from 1. */
  seq: number;
  id: string;
  time: string;
  type: RecordType;
  agent?: string;
  user?: string;
  tenant?: string;
  grant?: string;
  action?: string;
  input?: Json;
  args?: Json;
  inputDigest?: string;
  reason?: { code: string; message: string; rule?: number; limit?: number };
  rule?: number;
  approval?: string;
  approvedBy?: string;
  /** The person who did this, for entries about grants and approval decisions. */
  by?: string;
  note?: string;
  /** The id of the earlier entry this one follows up on. */
  ref?: string;
  error?: string;
  detail?: JsonObject;
  /** The hash of the entry before this one. 64 zeros for the first entry. */
  prev: string;
  alg: 'sha256' | 'hmac-sha256';
  hash: string;
}

/** A position in the record and the hash found there. Keep one somewhere safe to prove later that nothing before it changed. */
export interface Checkpoint {
  seq: number;
  hash: string;
}

export interface VerifyProblem {
  /** The position of the entry with the problem, or 0 when it concerns the record as a whole. */
  seq: number;
  problem: string;
}

export interface VerifyResult {
  ok: boolean;
  chain: string;
  /** How many entries were checked. */
  checked: number;
  /** The position of the first entry checked. More than 1 means earlier entries were not part of the check. */
  firstSeq: number;
  /** The last entry checked. */
  head?: Checkpoint;
  problems: VerifyProblem[];
}

// --------------------------------------------------------------- actions

/** What the product says about one of its actions. All of it is optional. */
export interface ActionOptions<Input = any> {
  /** A name for people. */
  title?: string;
  /**
   * What the rules may look at. Left out, the rules see the call's input.
   * Use it to add facts the rules need and the input does not carry, such as
   * the amount of the invoice being paid. Must return an object.
   */
  args?: (input: Input, principal: Principal) => unknown | Promise<unknown>;
  /**
   * The call in words, for the person who is asked to approve it. If this
   * function fails, the request goes out without the words.
   */
  describe?: (input: Input, args: JsonObject) => string | Promise<string>;
  /**
   * Returns the input as the kit should keep it, in the record and in
   * approval requests, with anything that must not be kept taken out. It is
   * handed the input as JSON. The fingerprint still covers the real input.
   * What `args` returns is kept as it is, so leave secrets out of it.
   */
  redact?: (input: Json) => unknown;
}
