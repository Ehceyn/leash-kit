// Removes a build folder before it is built again, so that files of deleted sources do not linger.
import { rmSync } from 'node:fs';

for (const folder of process.argv.slice(2)) {
  if (!['build', 'dist'].includes(folder)) throw new Error(`refusing to remove ${folder}`);
  rmSync(new URL(`../${folder}`, import.meta.url), { recursive: true, force: true });
}
