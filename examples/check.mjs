/**
 * Runs every demo in both languages and checks that each prints exactly what
 * is kept in expected/, so that the examples, and the output quoted in the
 * documentation, cannot drift from what the code does. Then runs the scripts
 * that make every call the documentation shows.
 *
 *   node check.mjs            check
 *   node check.mjs --write    write expected/ anew from the TypeScript demos
 *
 * Needs `npm install` in typescript/ here, the library built
 * (`npm run build` in ../typescript), and a Python with leash-kit's
 * requirements for the examples (requirements.txt in python/). The Python to
 * use is taken from the PYTHON environment variable; `python` otherwise.
 */
import { spawnSync } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const python = process.env.PYTHON ?? 'python';
const write = process.argv.includes('--write');

const demos = [
  { name: 'walkthrough', node: 'walkthrough.ts', python: 'walkthrough.py' },
  { name: 'mcp-demo', node: 'mcp-demo.ts', python: 'mcp_demo.py' },
  { name: 'http-demo', node: 'http-demo.ts', python: 'http_demo.py' },
];

/** Ids and hashes differ from run to run; line ends differ from system to system. */
function steady(text) {
  return text
    .replace(/\r\n/g, '\n')
    .replace(/\b(gr|ap|ev)_[0-9a-f]{8,32}/g, '$1_...')
    .replace(/hash [0-9a-f]{16}/g, 'hash ................');
}

function run(command, args, cwd) {
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONPATH: join(here, '..', 'python', 'src') };
  const result = spawnSync(command, args, { cwd, env, encoding: 'utf8', timeout: 120_000 });
  if (result.error !== undefined) throw result.error;
  if (result.status !== 0) throw new Error(`${command} ${args.join(' ')} ended with ${result.status}:\n${result.stderr}`);
  return steady(result.stdout);
}

let failed = false;
mkdirSync(join(here, 'expected'), { recursive: true });
for (const demo of demos) {
  const file = join(here, 'expected', `${demo.name}.txt`);
  const fromNode = run(process.execPath, [demo.node], join(here, 'typescript'));
  if (write) {
    writeFileSync(file, fromNode);
    console.log(`wrote expected/${demo.name}.txt`);
  }
  const expected = readFileSync(file, 'utf8').replace(/\r\n/g, '\n');
  const fromPython = run(python, [demo.python], join(here, 'python'));
  for (const [language, printed] of [['TypeScript', fromNode], ['Python', fromPython]]) {
    if (printed === expected) {
      console.log(`ok    ${demo.name} (${language})`);
      continue;
    }
    failed = true;
    console.log(`FAIL  ${demo.name} (${language}) does not print what expected/${demo.name}.txt holds:`);
    const want = expected.split('\n');
    const got = printed.split('\n');
    const at = want.findIndex((line, index) => line !== got[index]);
    console.log(`  line ${at + 1}\n  expected: ${want[at]}\n  printed:  ${got[at]}`);
  }
}

// The calls the documentation shows, run once in each language.
for (const [language, command, script, folder] of [
  ['TypeScript', process.execPath, 'guide-check.ts', 'typescript'],
  ['Python', python, 'guide_check.py', 'python'],
]) {
  const printed = run(command, [script], join(here, folder)).trim();
  if (printed === 'ok') {
    console.log(`ok    documented calls (${language})`);
  } else {
    failed = true;
    console.log(`FAIL  documented calls (${language}) printed:\n${printed}`);
  }
}
process.exit(failed ? 1 : 0);
