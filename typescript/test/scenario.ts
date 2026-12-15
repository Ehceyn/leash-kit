/**
 * Runs a scenario: a list of steps against a kit with a fixed clock and ids
 * that count up. The same scenario files are run by the Python library, and
 * both must give the same answers, the same record and the same stored data,
 * byte for byte. See spec/vectors/README.md.
 */
import { isObject } from '../src/canonical.js';
import { LeashError } from '../src/errors.js';
import { Leash } from '../src/leash.js';
import { MemoryStore } from '../src/stores/memory.js';
import type { Store } from '../src/store.js';
import type { ActionOptions, Json, JsonObject } from '../src/types.js';

export interface ActionSpec {
  name: string;
  /** The rules see the row of `table` that the input's `from` field names. */
  args?: { from: string; table: Record<string, JsonObject> };
  /** Words for the approver. `{field}` stands for that field of the input, when it is text. */
  describe?: string;
  /** Fields of the input that are replaced with "[redacted]" before anything is kept. */
  redact?: string[];
}

export interface Step {
  op: string;
  /** Keeps the step's result under this name, for later steps to refer to with { "$ref": "name.path" }. */
  as?: string;
  [key: string]: unknown;
}

export interface Scenario {
  name: string;
  about: string;
  /** The time on the clock when the scenario starts. */
  start: string;
  options: { approvalTtlSeconds?: number; maxStoredInputBytes?: number; recordKey?: string };
  actions: ActionSpec[];
  steps: Step[];
}

export interface ScenarioOutcome {
  /** One per step: { ok: value } or { error: { code, message } }. */
  results: Json[];
  /** Every record, by tenant ("" for none), as the lines an export gives. */
  records: Record<string, string[]>;
  /** Everything in the store at the end, by key. */
  store: Record<string, Json>;
  /** Problems reported through onError. A scenario expects none. */
  problems: string[];
}

function actionOptions(spec: ActionSpec): ActionOptions {
  const options: ActionOptions = {};
  const { args, describe, redact } = spec;
  if (args !== undefined) {
    options.args = (input: unknown) => {
      const name = isObject(input) ? input[args.from] : undefined;
      const row = typeof name === 'string' && Object.hasOwn(args.table, name) ? args.table[name] : undefined;
      return { ...(row ?? {}) };
    };
  }
  if (describe !== undefined) {
    options.describe = (input: unknown) =>
      describe.replace(/\{([A-Za-z]+)\}/g, (_all, field: string) => {
        const value = isObject(input) ? input[field] : undefined;
        return typeof value === 'string' ? value : '?';
      });
  }
  if (redact !== undefined) {
    options.redact = (input: Json) => {
      if (!isObject(input)) return input;
      const copy: JsonObject = { ...input };
      for (const field of redact) if (Object.hasOwn(copy, field)) copy[field] = '[redacted]';
      return copy;
    };
  }
  return options;
}

/** Runs a scenario on a fresh store: one in memory, unless another is given. */
export async function runScenario(scenario: Scenario, store: Store = new MemoryStore()): Promise<ScenarioOutcome> {
  let time = Date.parse(scenario.start);
  let counter = 0;
  const problems: string[] = [];
  const leash = new Leash({
    store,
    now: () => new Date(time),
    ids: (prefix) => `${prefix}${String(++counter).padStart(4, '0')}`,
    onError: (error, context) => problems.push(`${context}: ${String(error)}`),
    ...scenario.options,
  });
  for (const spec of scenario.actions) leash.defineAction(spec.name, actionOptions(spec));

  const saved: Record<string, unknown> = {};
  const resolve = (value: unknown): any => {
    if (Array.isArray(value)) return value.map(resolve);
    if (!isObject(value)) return value;
    const keys = Object.keys(value);
    if (keys.length === 1 && keys[0] === '$ref') {
      let current: unknown = saved;
      for (const part of String(value.$ref).split('.')) current = isObject(current) ? current[part] : undefined;
      if (current === undefined) throw new Error(`the scenario refers to ${String(value.$ref)}, which is not there`);
      return current;
    }
    return Object.fromEntries(keys.map((key) => [key, resolve(value[key])]));
  };

  const run = async (step: any): Promise<unknown> => {
    switch (step.op) {
      case 'clock':
        if (step.set !== undefined) time = Date.parse(step.set);
        if (step.forward !== undefined) time += step.forward * 1000;
        return new Date(time).toISOString();
      case 'grants.create':
        return leash.grants.create(step.input, step.options ?? {});
      case 'grants.update':
        return leash.grants.update(step.id, step.patch, step.options);
      case 'grants.suspend':
        return leash.grants.suspend(step.id, step.options);
      case 'grants.resume':
        return leash.grants.resume(step.id, step.options);
      case 'grants.revoke':
        return leash.grants.revoke(step.id, step.options);
      case 'grants.revokeAgent':
        return leash.grants.revokeAgent(step.agentId, step.options);
      case 'grants.get':
        return leash.grants.get(step.id);
      case 'grants.find':
        return leash.grants.find(step.principal);
      case 'grants.list':
        return leash.grants.list(step.query ?? {});
      case 'grants.usage':
        return leash.grants.usage(step.id);
      case 'authorize': {
        const decision = await leash.authorize(step.request);
        if (decision.status !== 'allowed') return decision;
        if (step.then === 'complete') await decision.complete();
        else if (step.then === 'release') await decision.release();
        else if (isObject(step.then)) await decision.fail(step.then.fail);
        const { complete: _complete, fail: _fail, release: _release, ...data } = decision;
        return data;
      }
      case 'approvals.approve':
        return leash.approvals.approve(step.id, step.options);
      case 'approvals.reject':
        return leash.approvals.reject(step.id, step.options);
      case 'approvals.get':
        return leash.approvals.get(step.id);
      case 'approvals.list':
        return leash.approvals.list(step.query ?? {});
      case 'record.verify':
        return leash.record.verify(step.query ?? {});
      case 'record.checkpoint':
        return leash.record.checkpoint(step.query ?? {});
      case 'record.read':
        return leash.record.read(step.query ?? {});
      default:
        throw new Error(`the scenario has an unknown step: ${String(step.op)}`);
    }
  };

  const results: Json[] = [];
  for (const raw of scenario.steps) {
    const { as, expect: _expect, ...rest } = raw;
    let step: unknown;
    try {
      step = resolve(rest);
    } catch (error) {
      throw new Error(`step ${results.length + 1} of "${scenario.name}": ${String(error)}. The step before it gave ${JSON.stringify(results.at(-1))}`);
    }
    let result: Json;
    try {
      const value = await run(step);
      // Through JSON, so that what is compared is plain data.
      result = { ok: value === undefined ? null : (JSON.parse(JSON.stringify(value)) as Json) };
    } catch (error) {
      if (!(error instanceof LeashError)) throw error;
      result = { error: { code: error.code, message: error.message } };
    }
    if (as !== undefined) saved[as] = (result as JsonObject).ok;
    results.push(result);
  }

  const records: Record<string, string[]> = {};
  for (const tenantId of (await leash.record.tenants()).sort()) {
    const lines: string[] = [];
    for await (const line of leash.record.export({ tenantId })) lines.push(line.trimEnd());
    records[tenantId] = lines;
  }
  const stored: Record<string, Json> = {};
  for (const item of await store.list('')) stored[item.key] = item.value;
  return { results, records, store: stored, problems };
}
