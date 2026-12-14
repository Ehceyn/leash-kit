/**
 * leash-kit verify: checks an exported record file. Anyone who has the file
 * can run it; it needs no access to the product that wrote the record.
 */
import { createReadStream } from 'node:fs';

import { Verifier, type VerifyOptions } from './record.js';
import type { VerifyResult } from './types.js';

const USAGE = `Usage: leash-kit verify <file> [options]

Checks a record exported as JSON Lines (one entry per line): that no entry
was changed, removed, inserted or reordered.

Options:
  --expect <seq>:<hash>   A checkpoint saved earlier. The check fails unless the
                          record still holds exactly that hash at that position.
  --key-env <NAME>        The record was written with a key: read it, as text,
                          from this environment variable.
  --key-hex-env <NAME>    The same, for a key given as bytes: read it, as hex
                          digits, from this environment variable.
  --json                  Print the result as JSON.

Exit code: 0 the record is intact, 1 it is not, 2 the check could not be run.
`;

class UsageError extends Error {}

/**
 * The lines of a file. A line ends at a line feed and nowhere else: text
 * inside an entry may hold characters that other tools take for line breaks
 * (U+2028, U+2029, U+0085), and those must stay inside their line.
 */
async function* linesOf(file: string): AsyncGenerator<string> {
  let rest = '';
  for await (const chunk of createReadStream(file, { encoding: 'utf8' })) {
    rest += chunk as string;
    let start = 0;
    for (let end = rest.indexOf('\n', start); end !== -1; end = rest.indexOf('\n', start)) {
      yield rest.slice(start, end);
      start = end + 1;
    }
    rest = rest.slice(start);
  }
  if (rest !== '') yield rest;
}

export interface CliIo {
  out: (text: string) => void;
  err: (text: string) => void;
  env: Record<string, string | undefined>;
}

/** Runs the command line and returns the exit code. */
export async function main(argv: string[], io: CliIo): Promise<number> {
  try {
    if (argv.length === 0 || argv.includes('--help') || argv.includes('-h')) {
      io.out(USAGE);
      return argv.length === 0 ? 2 : 0;
    }
    const [command, ...rest] = argv;
    if (command !== 'verify') throw new UsageError(`unknown command "${command}"`);
    let file: string | undefined;
    let json = false;
    const options: VerifyOptions = {};
    for (let i = 0; i < rest.length; i++) {
      const arg = rest[i] as string;
      const value = () => {
        const next = rest[++i];
        if (next === undefined) throw new UsageError(`${arg} needs a value`);
        return next;
      };
      if (arg === '--json') json = true;
      else if (arg === '--expect') {
        const match = /^(\d+):([0-9a-f]{64})$/.exec(value());
        const seq = match ? Number(match[1]) : 0;
        // A position is a whole number from 1 to 2^53 - 1. Anything else is a typing mistake, not a checkpoint.
        if (!match || !Number.isSafeInteger(seq) || seq < 1) throw new UsageError('--expect must look like 152:<64 hex digits>');
        options.expect = { seq, hash: match[2] as string };
      } else if (arg === '--key-env' || arg === '--key-hex-env') {
        const name = value();
        const secret = io.env[name];
        if (secret === undefined || secret === '') throw new UsageError(`the environment variable ${name} is not set`);
        if (arg === '--key-env') options.key = secret;
        else {
          if (!/^([0-9a-fA-F]{2})+$/.test(secret)) throw new UsageError(`the environment variable ${name} does not hold hex digits`);
          options.key = Uint8Array.from(Buffer.from(secret, 'hex'));
        }
      } else if (arg.startsWith('--')) throw new UsageError(`unknown option ${arg}`);
      else if (file === undefined) file = arg;
      else throw new UsageError('give one file');
    }
    if (file === undefined) throw new UsageError('give the file to check');

    const verifier = new Verifier(options);
    let lineNumber = 0;
    let unreadable = 0;
    for await (const raw of linesOf(file)) {
      lineNumber += 1;
      // Some editors and shells put a byte order mark at the start of a file.
      const line = lineNumber === 1 ? raw.replace(/^\uFEFF/, '') : raw;
      // Empty lines, and the carriage return of a file with Windows line ends, are not entries.
      if (/^[ \t\r\n]*$/.test(line)) continue;
      let entry: unknown;
      try {
        entry = JSON.parse(line);
      } catch {
        unreadable += 1;
        entry = `line ${lineNumber} is not JSON`;
      }
      verifier.add(entry);
    }
    const result = verifier.finish();
    if (json) io.out(JSON.stringify(result, null, 2) + '\n');
    else io.out(report(file, result, unreadable));
    return result.ok ? 0 : 1;
  } catch (error) {
    if (error instanceof UsageError) {
      io.err(`leash-kit: ${error.message}\n\n${USAGE}`);
    } else {
      io.err(`leash-kit: ${error instanceof Error ? error.message : String(error)}\n`);
    }
    return 2;
  }
}

function report(file: string, result: VerifyResult, unreadable: number): string {
  const lines: string[] = [];
  const name = result.chain === '' ? 'no tenant' : `tenant "${result.chain}"`;
  if (result.checked === 0) {
    lines.push(`${file}: no entries.`);
  } else {
    lines.push(`${file}: ${result.checked} ${result.checked === 1 ? 'entry' : 'entries'} (${name}), positions ${result.firstSeq} to ${result.head?.seq ?? '?'}.`);
  }
  if (result.ok) {
    lines.push('INTACT. Every entry matches its hash and follows the entry before it.');
    if (result.head !== undefined) {
      lines.push(`Checkpoint: ${result.head.seq}:${result.head.hash}`);
      lines.push('Keep the checkpoint somewhere the keeper of the record cannot reach. Passing it to');
      lines.push('--expect later proves that nothing up to this point was changed or removed.');
    }
  } else {
    lines.push('NOT INTACT.');
    for (const problem of result.problems) {
      lines.push(problem.seq === 0 ? `  ${problem.problem}` : `  entry ${problem.seq}: ${problem.problem}`);
    }
    if (unreadable > 0) lines.push(`  ${unreadable} ${unreadable === 1 ? 'line is' : 'lines are'} not JSON.`);
  }
  return lines.join('\n') + '\n';
}
