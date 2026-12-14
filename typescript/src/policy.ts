/**
 * The rules of a grant: checking that they are well formed, and deciding what
 * they say about one call.
 *
 * Nothing in this file reads a clock, a store or the network. Given the same
 * rules and the same call it always gives the same answer, and the Python
 * library gives that answer too (spec/vectors/policy.json holds the cases
 * both are tested against).
 */
import { LeashError } from './errors.js';
import { NumberNotJsonError, isObject, toJson } from './canonical.js';
import type { Condition, Effect, JsonObject, Limit, LimitInput, Operator, Period, Rule, RuleInput } from './types.js';

const ACTION_NAME = /^[A-Za-z0-9_][A-Za-z0-9_.:/-]{0,127}$/;
// The parts of a path, separated by dots. A part holds no dot, no space of any kind and no control character.
// The class is spelled out, and not written as \s, so that every implementation reads it the same way.
const PART = '[^.\\u0000-\\u0020\\u007f-\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]+';
const ARG_PATH = new RegExp(`^${PART}(\\.${PART})*$`);
const EFFECTS: readonly Effect[] = ['allow', 'approve', 'deny'];
const OPERATORS: readonly Operator[] = ['eq', 'ne', 'in', 'nin', 'lt', 'lte', 'gt', 'gte', 'exists'];
const PERIODS: readonly Period[] = ['minute', 'hour', 'day', 'month', 'grant'];

const MAX_RULES = 200;
const MAX_LIMITS = 50;
const MAX_CONDITIONS = 20;
const MAX_PATTERNS = 100;
const MAX_LIST = 1000;
const MAX_NOTE = 500;

function invalid(where: string, problem: string): never {
  throw new LeashError('invalid_grant', `${where}: ${problem}`);
}

/** Checks the name of an action: letters, digits and `_ . : / -`, at most 128 characters. */
export function checkActionName(value: unknown): string {
  if (typeof value !== 'string' || !ACTION_NAME.test(value)) {
    throw new LeashError(
      'invalid_request',
      `an action name must be 1 to 128 letters, digits or _ . : / - and start with a letter, digit or _ (got ${JSON.stringify(value)})`,
    );
  }
  return value;
}

/** True when the pattern covers the action. `*` covers everything; `pay.*` covers every name that starts with `pay.`. */
export function patternMatches(pattern: string, action: string): boolean {
  if (pattern.endsWith('*')) return action.startsWith(pattern.slice(0, -1));
  return pattern === action;
}

function checkPattern(value: unknown, where: string): string {
  if (typeof value !== 'string') invalid(where, 'must be a string');
  const stem = value.endsWith('*') ? value.slice(0, -1) : value;
  if (stem.includes('*')) invalid(where, 'may contain * only as its last character');
  if (stem === '' ? value !== '*' : !ACTION_NAME.test(stem)) {
    invalid(where, `is not an action name or a pattern such as "payments.*" (got ${JSON.stringify(value)})`);
  }
  return value;
}

function checkPatterns(value: unknown, where: string, known?: ReadonlySet<string>): string[] {
  const list = Array.isArray(value) ? value : [value];
  if (list.length === 0) invalid(where, 'must name at least one action');
  if (list.length > MAX_PATTERNS) invalid(where, `must name at most ${MAX_PATTERNS} actions`);
  const patterns = list.map((item, index) => checkPattern(item, Array.isArray(value) ? `${where}[${index}]` : where));
  if (known !== undefined) {
    for (const pattern of patterns) {
      const matchesSomething = [...known].some((action) => patternMatches(pattern, action));
      if (!matchesSomething) {
        invalid(
          where,
          `"${pattern}" matches none of the actions this product defines. Check the spelling, or allow unknown actions for this grant`,
        );
      }
    }
  }
  return patterns;
}

function checkNote(value: unknown, where: string): string | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== 'string' || !value.isWellFormed()) invalid(where, 'must be a string');
  if ([...value].length > MAX_NOTE) invalid(where, `must be at most ${MAX_NOTE} characters`);
  return value;
}

function checkPath(value: unknown, where: string): string {
  if (typeof value !== 'string' || [...value].length > 200 || !ARG_PATH.test(value)) {
    invalid(where, 'must name an argument, such as "amount" or "supplier.country"');
  }
  return value;
}

function onlyKeys(value: unknown, allowed: readonly string[], where: string): asserts value is Record<string, unknown> {
  if (!isObject(value)) invalid(where, 'must be an object');
  // Sorted, so that the field named in the message does not depend on the order the fields were written in.
  for (const key of Object.keys(value).sort()) {
    if (!allowed.includes(key)) invalid(where, `has an unknown field "${key}" (known fields: ${allowed.join(', ')})`);
  }
}

/** The value as plain JSON, so that what is checked is what will be stored. */
function plain(value: unknown, where: string): unknown {
  try {
    return toJson(value);
  } catch (error) {
    if (error instanceof NumberNotJsonError) {
      return invalid(where, 'must not hold a number beyond what a JSON number holds exactly. Give it as text');
    }
    return invalid(where, 'must be plain data, nested at most 64 levels deep');
  }
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function checkCondition(value: unknown, where: string): Condition {
  onlyKeys(value, ['arg', 'op', 'value'], where);
  const arg = checkPath(value.arg, `${where}.arg`);
  const op = value.op as Operator;
  if (!OPERATORS.includes(op)) invalid(`${where}.op`, `must be one of ${OPERATORS.join(', ')}`);
  const operand = value.value;
  switch (op) {
    case 'eq':
    case 'ne':
      if (!(typeof operand === 'string' || typeof operand === 'boolean' || isFiniteNumber(operand))) {
        invalid(`${where}.value`, `must be a string, a number or true/false for "${op}"`);
      }
      break;
    case 'in':
    case 'nin': {
      if (!Array.isArray(operand) || operand.length === 0 || operand.length > MAX_LIST) {
        invalid(`${where}.value`, `must be a list of 1 to ${MAX_LIST} values for "${op}"`);
      }
      const allStrings = operand.every((item) => typeof item === 'string');
      const allNumbers = operand.every(isFiniteNumber);
      if (!allStrings && !allNumbers) {
        invalid(`${where}.value`, `must be a list of strings or a list of numbers for "${op}"`);
      }
      break;
    }
    case 'lt':
    case 'lte':
    case 'gt':
    case 'gte':
      if (!isFiniteNumber(operand)) invalid(`${where}.value`, `must be a number for "${op}"`);
      break;
    case 'exists':
      if (typeof operand !== 'boolean') invalid(`${where}.value`, 'must be true or false for "exists"');
      break;
  }
  return { arg, op, value: operand as Condition['value'] };
}

export interface CheckOptions {
  /** The actions the product has defined. A rule that can match none of them is refused as a likely typing mistake. */
  knownActions?: ReadonlySet<string>;
}

/** Checks rules as someone wrote them and returns them in stored form. Throws `LeashError` (`invalid_grant`) naming the faulty field. */
export function checkRules(input: unknown, options: CheckOptions = {}): Rule[] {
  const value = plain(input, 'rules');
  if (!Array.isArray(value)) invalid('rules', 'must be a list');
  if (value.length > MAX_RULES) invalid('rules', `must hold at most ${MAX_RULES} rules`);
  return value.map((item, index) => {
    const where = `rules[${index}]`;
    onlyKeys(item, ['action', 'effect', 'when', 'note'], where);
    if (item.action === undefined) invalid(`${where}.action`, 'is required');
    const action = checkPatterns(item.action, `${where}.action`, options.knownActions);
    const effect = item.effect as Effect;
    if (!EFFECTS.includes(effect)) invalid(`${where}.effect`, `must be one of ${EFFECTS.join(', ')}`);
    const rule: Rule = { action, effect };
    if (item.when !== undefined && item.when !== null) {
      if (!Array.isArray(item.when)) invalid(`${where}.when`, 'must be a list of conditions');
      if (item.when.length > MAX_CONDITIONS) invalid(`${where}.when`, `must hold at most ${MAX_CONDITIONS} conditions`);
      if (item.when.length > 0) {
        rule.when = item.when.map((condition, i) => checkCondition(condition, `${where}.when[${i}]`));
      }
    }
    const note = checkNote(item.note, `${where}.note`);
    if (note !== undefined) rule.note = note;
    return rule;
  });
}

/** How many decimal places a number is written with: 2 for 199.99, 0 for 100. */
function decimalPlaces(value: number): number {
  const text = JSON.stringify(value);
  const [mantissa = '', exponentText] = text.split('e');
  const fraction = mantissa.split('.')[1] ?? '';
  return Math.max(0, fraction.length - (exponentText === undefined ? 0 : Number(exponentText)));
}

/** Checks limits as someone wrote them and returns them in stored form. */
export function checkLimits(input: unknown, options: CheckOptions = {}): Limit[] {
  if (input === undefined || input === null) return [];
  const value = plain(input, 'limits');
  if (!Array.isArray(value)) invalid('limits', 'must be a list');
  if (value.length > MAX_LIMITS) invalid('limits', `must hold at most ${MAX_LIMITS} limits`);
  return value.map((item, index) => {
    const where = `limits[${index}]`;
    onlyKeys(item, ['action', 'max', 'per', 'sum', 'note'], where);
    const action =
      item.action === undefined || item.action === null
        ? ['*']
        : checkPatterns(item.action, `${where}.action`, options.knownActions);
    const per = item.per as Period;
    if (!PERIODS.includes(per)) invalid(`${where}.per`, `must be one of ${PERIODS.join(', ')}`);
    const max = item.max;
    if (!isFiniteNumber(max) || max < 0 || max > Number.MAX_SAFE_INTEGER) {
      invalid(`${where}.max`, 'must be a number that is zero or more');
    }
    const limit: Limit = { action, max: max === 0 ? 0 : max, per };
    if (item.sum !== undefined && item.sum !== null) {
      limit.sum = checkPath(item.sum, `${where}.sum`);
      if (decimalPlaces(max) > 6) invalid(`${where}.max`, 'may have at most 6 decimal places');
    } else if (!Number.isInteger(max)) {
      invalid(`${where}.max`, 'must be a whole number, because this limit counts calls. Add "sum" to cap a total instead');
    }
    const note = checkNote(item.note, `${where}.note`);
    if (note !== undefined) limit.note = note;
    return limit;
  });
}

// ------------------------------------------------------------ deciding

/** The value of one condition: it holds, it does not, or it cannot be told. */
type Truth = 'yes' | 'no' | 'unknown';

/** Follows a path such as `supplier.country` into the arguments. */
function lookup(args: JsonObject, path: string): { found: boolean; value?: unknown } {
  let current: unknown = args;
  for (const key of path.split('.')) {
    if (!isObject(current) || !Object.hasOwn(current, key)) return { found: false };
    current = current[key];
  }
  return { found: true, value: current };
}

/** The kind of a value, for comparing like with like. Numbers that are not finite have no kind. */
function kindOf(value: unknown): 'string' | 'number' | 'boolean' | undefined {
  if (typeof value === 'string') return 'string';
  if (typeof value === 'boolean') return 'boolean';
  if (isFiniteNumber(value)) return 'number';
  return undefined;
}

function test(condition: Condition, args: JsonObject): Truth {
  const { found, value } = lookup(args, condition.arg);
  if (condition.op === 'exists') return found === condition.value ? 'yes' : 'no';
  // An argument that is missing, or of another kind than the rule compares with,
  // cannot be judged. The rule decides below what that means; it never counts as "fine".
  if (!found) return 'unknown';
  const kind = kindOf(value);
  if (kind === undefined) return 'unknown';
  const holds = (answer: boolean): Truth => (answer ? 'yes' : 'no');
  switch (condition.op) {
    case 'eq':
    case 'ne': {
      if (kind !== kindOf(condition.value)) return 'unknown';
      return holds((value === condition.value) === (condition.op === 'eq'));
    }
    case 'in':
    case 'nin': {
      const list = condition.value as Array<string | number>;
      if (kind !== kindOf(list[0])) return 'unknown';
      return holds(list.includes(value as string | number) === (condition.op === 'in'));
    }
    default: {
      if (kind !== 'number') return 'unknown';
      const left = value as number;
      const right = condition.value as number;
      if (condition.op === 'lt') return holds(left < right);
      if (condition.op === 'lte') return holds(left <= right);
      if (condition.op === 'gt') return holds(left > right);
      return holds(left >= right);
    }
  }
}

/** All conditions together: one "no" settles it, otherwise one "unknown" leaves it open. */
function testAll(conditions: Condition[] | undefined, args: JsonObject): { truth: Truth; unclear?: string } {
  let unclear: string | undefined;
  for (const condition of conditions ?? []) {
    const truth = test(condition, args);
    if (truth === 'no') return { truth: 'no' };
    if (truth === 'unknown' && unclear === undefined) unclear = condition.arg;
  }
  return unclear === undefined ? { truth: 'yes' } : { truth: 'unknown', unclear };
}

/** What the rules say about one call. */
export interface Verdict {
  effect: Effect;
  /** The position, counting from 1, of the rule that decided. Absent when no rule applied, which means "deny". */
  rule?: number;
  /** The decision in words. */
  message: string;
  /**
   * An argument that a rule needed and could not read (missing, or of the
   * wrong kind). A rule that refuses or asks for approval is applied in that
   * case; a rule that allows is not.
   */
  unclear?: string;
}

const UNCLEAR = (arg: string) =>
  ` The rule could not be checked because "${arg}" is missing or of the wrong kind, so it was applied.`;

/**
 * Decides what a grant's rules say about one call.
 *
 * Every rule whose action matches is considered. A rule that refuses wins
 * over one that asks for approval, which wins over one that allows. If no
 * rule allows the call, it is refused.
 *
 * A condition on an argument that is missing or of the wrong kind cannot be
 * checked. Such a rule is applied if it refuses or asks for approval, and
 * skipped if it allows. Leaving an argument out can therefore never make a
 * call more permitted.
 */
export function evaluateRules(rules: readonly Rule[], action: string, args: JsonObject): Verdict {
  const first: Partial<Record<Effect, { rule: number; unclear?: string }>> = {};
  let skippedAllow: string | undefined;
  rules.forEach((rule, index) => {
    if (!rule.action.some((pattern) => patternMatches(pattern, action))) return;
    const { truth, unclear } = testAll(rule.when, args);
    if (truth === 'no') return;
    if (truth === 'unknown' && rule.effect === 'allow') {
      skippedAllow ??= unclear;
      return;
    }
    first[rule.effect] ??= unclear === undefined ? { rule: index + 1 } : { rule: index + 1, unclear };
  });

  const note = (position: number) => {
    const text = rules[position - 1]?.note;
    return text === undefined ? '' : ` Note on the rule: ${text}`;
  };

  if (first.deny) {
    const { rule, unclear } = first.deny;
    const message =
      `Rule ${rule} of the grant refuses "${action}".` + (unclear === undefined ? '' : UNCLEAR(unclear)) + note(rule);
    return unclear === undefined ? { effect: 'deny', rule, message } : { effect: 'deny', rule, message, unclear };
  }
  if (first.approve) {
    const { rule, unclear } = first.approve;
    const message =
      `Rule ${rule} of the grant asks for a person's approval of "${action}".` +
      (unclear === undefined ? '' : UNCLEAR(unclear)) +
      note(rule);
    return unclear === undefined ? { effect: 'approve', rule, message } : { effect: 'approve', rule, message, unclear };
  }
  if (first.allow) {
    const { rule } = first.allow;
    return { effect: 'allow', rule, message: `Rule ${rule} of the grant allows "${action}".` };
  }
  const message =
    `No rule of the grant allows "${action}".` +
    (skippedAllow === undefined
      ? ''
      : ` A rule that could allow it was not applied because "${skippedAllow}" is missing or of the wrong kind.`);
  return skippedAllow === undefined ? { effect: 'deny', message } : { effect: 'deny', message, unclear: skippedAllow };
}

/** Looks up the argument a limit adds up. */
export function readSummand(args: JsonObject, path: string): unknown {
  const { found, value } = lookup(args, path);
  return found ? value : undefined;
}
