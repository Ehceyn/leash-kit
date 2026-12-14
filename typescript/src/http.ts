import type { Approval, Denied, JsonObject, Pending } from './types.js';
import { compact } from './util.js';

export interface HttpAnswer {
  status: number;
  headers: Record<string, string>;
  body: JsonObject;
}

/**
 * For products that let agents in through an ordinary HTTP API: the response
 * to send when a call was refused or is waiting for approval.
 *
 * - Refused: `403` with `{ error: "action_denied", code, message }`.
 * - Waiting for approval: `202` with `{ status: "pending_approval", approvalId,
 *   expiresAt, message }` and a `Retry-After` header. Nothing has been done;
 *   the agent sends the same request again after a person approves.
 *
 * It returns plain data, so it fits any web framework.
 */
export function httpAnswerFor(decision: Denied | Pending, options: { approvalUrl?: (approval: Approval) => string } = {}): HttpAnswer {
  if (decision.status === 'denied') {
    return {
      status: 403,
      headers: { 'content-type': 'application/json' },
      body: compact({
        error: 'action_denied',
        code: decision.code,
        message: decision.message,
        rule: decision.rule,
        limit: decision.limit,
      }) as JsonObject,
    };
  }
  return {
    status: 202,
    headers: { 'content-type': 'application/json', 'retry-after': '30' },
    body: compact({
      status: 'pending_approval',
      approvalId: decision.approval.id,
      expiresAt: decision.approval.expiresAt,
      message: decision.message,
      approvalUrl: options.approvalUrl?.(decision.approval),
    }) as JsonObject,
  };
}
