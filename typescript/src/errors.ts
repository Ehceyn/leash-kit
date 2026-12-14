/**
 * What went wrong, as a word a program can test.
 *
 * - `invalid_request`: an argument to the kit is malformed (a bad id, a bad action name).
 * - `invalid_grant`: the rules or limits of a grant are malformed.
 * - `grant_exists`: the agent already holds a live grant for this user.
 * - `not_found`: no grant or approval request with that id.
 * - `wrong_state`: the grant or request is not in a state that allows this (for
 *   example, approving a request that has already been decided).
 * - `identity`: the caller could not be identified from its token.
 * - `conflict`: the store kept changing under us and we gave up. Safe to retry.
 * - `store`: the store returned something the kit cannot read.
 */
export type LeashErrorCode =
  | 'invalid_request'
  | 'invalid_grant'
  | 'grant_exists'
  | 'not_found'
  | 'wrong_state'
  | 'identity'
  | 'conflict'
  | 'store';

/** Every error the kit raises on purpose is one of these. */
export class LeashError extends Error {
  readonly code: LeashErrorCode;

  constructor(code: LeashErrorCode, message: string, options?: { cause?: unknown }) {
    super(message, options);
    this.name = 'LeashError';
    this.code = code;
  }
}
