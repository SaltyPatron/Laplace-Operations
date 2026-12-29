// Dispatch returns an ID before Actions necessarily exposes its run to GET.
// Retry visibility of that ID only. Never submit a second operation or mask a
// terminal job failure. Pass through progress for interactive CLI callers.
import {spawnSync} from 'node:child_process';
import {setTimeout as delay} from 'node:timers/promises';

const [repository, id] = process.argv.slice(2);
if (!/^[\w.-]+\/[\w.-]+$/.test(repository ?? '') || !/^\d+$/.test(id ?? ''))
  throw Error('Expected a GitHub repository and numeric workflow run ID');

const visibilityDeadline = Date.now() + 60000;
for (;;) {
  const result = spawnSync('gh', ['run', 'watch', id, '--repo', repository, '--exit-status', '--interval', '10'],
    {encoding: 'utf8', stdio: ['ignore', 'inherit', 'pipe']});
  if (result.error) throw result.error;
  if (result.stderr) process.stderr.write(result.stderr);
  if (result.status === 0) break;
  if (Date.now() >= visibilityDeadline || !/HTTP 404\b/.test(result.stderr) ||
      !result.stderr.includes('/actions/runs/' + id)) process.exit(result.status || 1);
  console.error('Waiting for Actions to expose accepted run ' + repository + '#' + id);
  await delay(3000);
}
