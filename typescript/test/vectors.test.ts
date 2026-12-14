/**
 * The vectors in spec/vectors are what the Python library is tested against.
 * This file makes sure they still say what this library does, and ties the
 * numbers in them to an outside source.
 */
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it } from 'node:test';

import { canonicalize } from '../src/canonical.js';
import { RFC8785_NUMBERS, VECTORS_DIR, buildVectors, fromBits, vectorText } from './make-vectors.js';

describe('the shared test vectors', () => {
  it('write numbers as the samples of RFC 8785, appendix B, are written', () => {
    for (const [bits, text] of RFC8785_NUMBERS) assert.equal(canonicalize(fromBits(bits)), text, bits);
  });

  it('are up to date: run "npm run vectors" after a change that is meant to alter them', async () => {
    const built = await buildVectors();
    const onDisk = readdirSync(VECTORS_DIR).filter((name) => name.endsWith('.json')).sort();
    assert.deepEqual(onDisk, Object.keys(built).sort());
    for (const [name, value] of Object.entries(built)) {
      const expected = vectorText(value);
      const actual = readFileSync(join(VECTORS_DIR, name), 'utf8').replaceAll('\r\n', '\n');
      // Compared piece by piece first, so that a difference is shown where it is and not as two long texts.
      assert.deepEqual(JSON.parse(actual), JSON.parse(expected), name);
      assert.equal(actual, expected, name);
    }
  });

  it('are plain ASCII, so no tool can change what they say on the way', () => {
    for (const name of readdirSync(VECTORS_DIR).filter((file) => file.endsWith('.json'))) {
      assert.ok(/^[\n\x20-\x7e]*$/.test(readFileSync(join(VECTORS_DIR, name), 'utf8').replaceAll('\r\n', '\n')), name);
    }
  });
});
