import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

const here = (name) => fileURLToPath(new URL(name, import.meta.url));
const gh = (path) => execFileSync('gh', ['api', 'repos/SaltyPatron/' + path], {encoding:'utf8', timeout:30000});
const head = (name) => JSON.parse(gh(name + '/commits/main')).sha;

export function inspect() {
  const product = head('Laplace');
  const operations = head('Laplace-Operations');
  const bytes = Buffer.from(JSON.parse(gh('Laplace-Operations/contents/components.lock.tsv?ref=' + operations)).content, 'base64');
  const lock = createHash('sha256').update(bytes).digest('hex');
  const components = {};
  const errors = [];
  for (const line of bytes.toString().split(/\r?\n/)) {
    if (!line || line.startsWith('#')) continue;
    const [, repo, sha] = line.split('\t');
    if (!/^[A-Za-z0-9-]+$/.test(repo) || !/^[0-9a-f]{40}$/.test(sha) || components[repo])
      throw Error('Malformed published lock');
    components[repo] = sha;
    if (head(repo) !== sha) errors.push(repo + ' main differs from the verified lock');
  }
  const result = {product, operations, components, lock, hosts:{}, errors};
  const input = readFileSync(here('installed-release.py'), 'utf8').replaceAll('\r','');
  for (const name of ['hart-server', 'hart-prod']) {
    try {
      const data = execFileSync('ssh', ['-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','ConnectTimeout=12', name, 'python3', '-I', '-', name], {encoding:'utf8', input, timeout:120000});
      const host = result.hosts[name] = JSON.parse(data);
      const check = (ok, message) => { if (!ok) errors.push(name + ' ' + message); };
      const expectedWeb = components['Laplace-UI'] ?? product;
      check(host.product === product && host.web === expectedWeb, 'application or web revision differs from main/lock');
      check(host.operations && host.lock === lock, 'installed lock differs from published lock');
      check(host.receipt && !host.damaged.length, 'missing or damaged release inventory ' + host.damaged.join(', '));
      check(host.connector === components['Laplace-UCI'] && host.connectorMatches, 'connector selection or payload differs');
      for (const [unit, state] of Object.entries(host.services))
        check(state.ActiveState === 'active' && Number(state.MainPID) > 0 && state.InvocationID, unit + ' inactive');
      for (const [lib, parts] of Object.entries(host.libraries))
        check(parts['.'] && new Set(Object.values(parts)).size === 1, lib + ' missing or inconsistent');
      for (const [file, hash] of Object.entries(host.caches)) check(hash, file + ' missing');
      if (name === 'hart-server') {
        const db = host.database;
        for (const repo of ['Laplace-Native','Laplace-Engine','Laplace-MCP'])
          check(host.modular.revisions[repo] === components[repo], repo + ' modular selection differs');
        check(db.extension === db.available && db.moduleMatches && db.bindings > 0, 'SQL module or extension mismatch');
        check(db.routeFingerprint && [5,6,7,8].every(n => db.leaderboard?.[n] === 'mask256'), 'missing routes or mask256 overload');
        for (const [file, hash] of Object.entries(db.cacheDigests))
          check(hash && host.caches[file] === hash, file + ' differs between PostgreSQL and product');
      }
    } catch (error) {
      errors.push(name + ' inspection failed, exit ' + (error.status ?? error.code ?? 'invalid response'));
    }
  }
  const staging = result.hosts['hart-server'], production = result.hosts['hart-prod'];
  if (staging && production) {
    for (const field of ['operations','receipt','libraries','caches'])
      if (JSON.stringify(staging[field]) !== JSON.stringify(production[field])) errors.push('Cross-host mismatch in ' + field);
  }
  try {
    const route = result.route = JSON.parse(execFileSync('pwsh', ['-NoProfile','-File',
      here('../acceptance/cloud-off-serving.ps1'), '-InspectFallback'], {encoding:'utf8', timeout:120000}));
    if (!route.database.matched_session || route.route.release !== production?.product)
      errors.push('Serving route does not match the installed product and substrate');
  } catch {
    errors.push('Could not verify the production connection to hart-server. Check the active substrate target.');
  }
  if (head('Laplace') !== product || head('Laplace-Operations') !== operations)
    errors.push('Published selection changed while reading the installations');
  return result;
}
