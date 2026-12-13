import {test} from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {inventory} from './operations.mjs';
import {branchState, worktreeEntries} from './publication.mjs';

test('publication includes unfetched GitHub branches and unpublished local refs', () => {
  const local = [{name:'main',sha:'A'}, {name:'wip',sha:'B'}];
  const remote = [{name:'main',sha:'C'}, {name:'agent/ui',sha:'D'}];
  const refs = branchState(local, remote, 'main');
  assert.deepEqual(refs.map(r => [r.name,r.state]),
    [['agent/ui','remote-only'],['main','different'],['wip','local-only']]);
  assert.throws(() => branchState(local, [], 'main'), /default branch/);
});

test('worktree records preserve spaces, detached revisions and stale entries', () => {
  const records = worktreeEntries('worktree /work/one two\0HEAD a\0branch refs/heads/main\0\0' +
    'worktree /work/review\0HEAD b\0detached\0locked in use\0\0' +
    'worktree /work/missing\0HEAD c\0prunable path missing\0\0');
  assert.equal(records[0].path, '/work/one two');
  assert.equal(records[0].branch, 'main');
  assert.equal(records[1].branch, null);
  assert.equal(records[1].revision, 'b');
  assert.ok(records[1].locked && records[2].prunable);
});

// Use the actual operator checkout. The CI checkout can lack product siblings.
const root = fileURLToPath(new URL('../../', import.meta.url));
const graph = inventory(path.resolve(root));
const rows = new Map(graph.scripts.map(node => [node.file, node]));

test('deployment and ingestion share an event implementation', () => {
  const events = rows.get('Laplace-Operations/operation-events.sh');
  assert.match(events.sha256, /^[0-9a-f]{64}$/);
  for (const entry of ['deploy.sh', 'ingest.sh']) {
    const file = 'Laplace-Operations/' + entry;
    assert.ok(events.referencedBy.some(edge => edge.file === file && edge.line > 0));
    assert.ok(rows.get(file).references.some(edge => edge.file === events.file));
  }
});

test('registration distinguishes a check from an unimplemented entry', () => {
  for (const check of graph.checks) {
    if (!check.implemented) assert.equal(check.entry, null);
    if (check.entry) assert.ok(rows.get(check.entry).checks.includes(check.id));
  }
  const probe = rows.get('Laplace-Operations/acceptance/role_evidence.py');
  assert.ok(probe.checks.includes('transfer-map') && probe.checks.includes('transfer-evidence'));
  assert.equal(rows.get('Laplace-Operations/.github/workflows/deployment-contracts.yml').kind, 'workflow');
  if (!graph.missing.includes('Laplace') && rows.has('Laplace/web/package.json')) {
    assert.equal(rows.get('Laplace/web/e2e/operator.spec.ts')?.kind, 'check');
  }
});
