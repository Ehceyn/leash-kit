/**
 * leash-kit: limits, approvals, a tamper-evident record and an off switch for
 * AI agents that act inside your product.
 *
 * Start with `new Leash({ store })`, give an agent a grant with
 * `leash.grants.create`, and put every action the agent can take through
 * `leash.run`. For MCP servers see `leash-kit/mcp`.
 */
export { Leash, type LeashOptions } from './leash.js';
export { LeashError, type LeashErrorCode } from './errors.js';
export { Grants, type CreateOptions, type GrantQuery, type StatusOptions, type UpdateOptions } from './grants.js';
export { Approvals, type ApprovalQuery, type DecideOptions } from './approvals.js';
export { GENESIS, RecordLog, Verifier, verifyEntries, type RecordQuery, type VerifyOptions } from './record.js';
export { MemoryStore } from './stores/memory.js';
export type { Store, StoredItem } from './store.js';
export { principalFromClaims, type IdentityOptions } from './identity.js';
export { httpAnswerFor, type HttpAnswer } from './http.js';
export { checkLimits, checkRules, evaluateRules, type Verdict } from './policy.js';
export { describeLimit } from './limits.js';
export { NotJsonError, callDigest, canonicalize, toJson } from './canonical.js';
export type {
  ActionOptions,
  ActionRequest,
  Allowed,
  Approval,
  ApprovalStatus,
  Checkpoint,
  Condition,
  Decision,
  Denied,
  DenyCode,
  Effect,
  Grant,
  GrantInput,
  GrantPatch,
  GrantStatus,
  Json,
  JsonObject,
  Limit,
  LimitInput,
  LimitUsage,
  Operator,
  Outcome,
  Pending,
  Period,
  Principal,
  RecordEntry,
  RecordType,
  Rule,
  RuleInput,
  RunOptions,
  RunResult,
  VerifyProblem,
  VerifyResult,
} from './types.js';
