// Offline references, not an assertion that a script ran or can be deleted.
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {publication, summarizePublication} from './publication.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repositories = ['Laplace-Operations', 'Laplace', 'Laplace-Native', 'Laplace-postgres',
  'Laplace-Engine', 'Laplace-MCP', 'Laplace-UCI', 'Laplace-UI', 'Laplace-Prototype', 'Laplace-Conventional',
  'Laplace-Wiki', 'Salty-Suite', 'ScriptWriter', 'code-search'];
const source = /(?:\.(?:sh|bash|ps1|psm1|py|cmd|bat|mjs|cjs|rb|sql|cmake|targets|service|timer)|(?:^|\/)(?:laplace-ops|Makefile|CMakeLists.txt|package.json|laplace.env)|^\.github\/.+\.ya?ml)$/i;
const scripted = /(?:^|\/)(?:scripts|tools|audit|tests?|e2e|\.github)\/.+\.(?:js|jsx|ts|tsx)$/i;
const indicators = {
  database: /\b(?:ALTER|CREATE|TRUNCATE|DROP|DELETE FROM|INSERT INTO)\s+(?:TABLE|DATABASE|EXTENSION|ROLE|SCHEMA|INDEX|app\.)/i,
  service: /\b(?:systemctl\s+(?:restart|stop|start|enable|disable|reload)|(?:Restart|Start|Stop)-Service)\b/i,
  install: /\b(?:cmake(?:\.exe)? --install|install -[Dm]|dotnet publish|Copy-Item)\b/i,
  dispatch: /\b(?:gh workflow run|workflow_dispatch|repository_dispatch)\b/,
  cloud: /\bgcloud compute instances (?:start|stop|resume|add-metadata|remove-metadata)\b/,
  network: /\b(?:ssh|scp|rsync|curl|Invoke-RestMethod|Invoke-WebRequest)\b/i,
  verification: /\b(?:ctest|unittest|pytest|dotnet test|playwright test|node --test)\b/,
};
function checkout(root, name) {
  const dir = path.join(root, name);
  if (!fs.existsSync(path.join(dir,'.git'))) return null;
  const git = (...args) => execFileSync('git',['-c','safe.directory='+dir.replaceAll('\\','/'),'-C',dir,...args],
    {encoding:'utf8', maxBuffer: 32 * 1024 * 1024, stdio:['ignore','pipe','pipe']});
  const listed = git('ls-files','-co','--exclude-standard','-z').split('\0');
  const selected = [...new Set(listed.filter(f => (source.test(f) || scripted.test(f))
    && !/(^|\/)(?:Laplace-Refactor|node_modules|vendor|third.party|Repositories|\.venv|dist|build)\//i.test(f)))].sort();
  const paths = selected.filter(f => {
    const file = path.join(dir, f);
    return fs.existsSync(file) && fs.lstatSync(file).isFile() && fs.realpathSync(file).startsWith(fs.realpathSync(dir)+path.sep);
  });
  return {revision:git('rev-parse','HEAD').trim(), paths};
}
function append(map, key, value) {
  if (!map.has(key)) map.set(key, []);
  map.get(key).push(value);
}
export function inventory(root) {
  const revisions = {}, missing = [], nodes = new Map(), names = new Map(), hashes = new Map();
  for (const repo of repositories) {
    const selected = checkout(root,repo);
    if (!selected) { missing.push(repo); continue; }
    revisions[repo] = selected.revision;
    for (const relative of selected.paths) {
      const file = repo+'/'+relative;
      const content = fs.readFileSync(path.join(root,file));
      const sha256 = createHash('sha256').update(content).digest('hex');
      const lines = content.toString('utf8').split(/\r?\n/);
      const kind = relative.startsWith('.github/workflows/') ? 'workflow'
        : /(^|\/)(?:tests?|e2e|acceptance)(\/|[-.])/.test(relative) ? 'check' : 'source';
      nodes.set(file,{file,kind,sha256,lines,references:[],referencedBy:[],indicators:{},checks:[]});
      append(names,path.posix.basename(file),file);
      append(hashes,sha256,file);
    }
  }
  const criteria = path.join(root,'Laplace-Operations/acceptance/criteria.json');
  const checks = fs.existsSync(criteria) ? JSON.parse(fs.readFileSync(criteria,'utf8')).criteria.flatMap(c =>
    c.checks.map(t => ({id:t.id,criterion:c.id,owner:c.owner,platform:t.platform,
      implemented:Array.isArray(t.argv),entry:(t.argv||[]).map(a=>'Laplace-Operations/'+a).find(a=>nodes.has(a)) || null}))) : [];
  for (const check of checks) if (check.entry) nodes.get(check.entry).checks.push(check.id);
  const unresolved = [];
  for (const node of nodes.values()) {
    const repo = node.file.split('/')[0];
    node.lines.forEach((line,index) => {
      if (/^\s*(?:#|\/\/|-- |REM )/.test(line)) return;
      for (const [key,re] of Object.entries(indicators)) if (re.test(line)) node.indicators[key] ??= index+1;
      const local = line.replaceAll('\\','/').replace(/\$(?:here|PSScriptRoot|\{here\}|\{PSScriptRoot\})\//gi, './');
      for (const token of new Set(local.match(/[\w./-]+/g) || [])) {
        const base = path.posix.basename(token);
        if (!names.has(base) || !base.includes('.') && base !== 'laplace-ops') continue;
        const suffix = token.replace(/^(?:\.\.?\/|\/)+/,'');
        const candidates = names.get(base);
        const localPath = path.posix.join(path.posix.dirname(node.file),token);
        const exact = candidates.filter(p => p===localPath ||
          (!token.startsWith('.') && (p===suffix || p===repo+'/'+suffix)));
        const ends = candidates.filter(p=>p.endsWith('/'+suffix));
        const hits = exact.length ? exact : ends.length ? ends : token===base ? candidates : [];
        if (hits.length>1) unresolved.push({file:node.file,line:index+1,basename:base});
        if (hits.length!==1 || hits[0]===node.file) continue;
        node.references.push({file:hits[0],line:index+1});
        nodes.get(hits[0]).referencedBy.push({file:node.file,line:index+1});
      }
    });
    delete node.lines;
  }
  return {revisions,missing,checks,unresolved,identical:[...hashes.values()].filter(group=>group.length>1),
    scripts:[...nodes.values()]};
}
if (process.argv[1] && path.resolve(process.argv[1])===fileURLToPath(import.meta.url)) {
  const args=process.argv.slice(2);
  if (args.some(arg=>!['--json','--published','--installed'].includes(arg)) || new Set(args).size!==args.length ||
      (args.includes('--published') && args.includes('--installed')))
    throw Error('usage: inventory [--published|--installed] [--json]');
  const root=path.resolve(here,'../..');
  if (args.includes('--installed')) {
    const {inspect} = await import('./installed-release.mjs');
    const result = inspect();
    if (args.includes('--json')) console.log(JSON.stringify(result));
    else {
      for (const [host, item] of Object.entries(result.hosts)) {
        console.log(host, item.product, 'Operations', item.operations, 'UCI', item.connector);
        for (const [unit, state] of Object.entries(item.services)) console.log(' ', unit, state.ActiveState, state.ActiveEnterTimestamp);
        if (item.database) console.log(' ', item.database.database, item.database.extension, item.database.modules, item.database.bindings, 'C routines');
      }
      console.log('Production route', result.route?.route?.substrate, 'hart-cloud', result.route?.cloud_state);
      console.log(result.errors.length ? result.errors.join('\n') : 'Installed releases match published product and component lock.');
    }
    if (result.errors.length) process.exitCode=1;
  } else if (args.includes('--published')) {
    const report=publication(root,repositories);
    console.log(args.includes('--json') ? JSON.stringify(report) : summarizePublication(report));
    if (report.some(row=>row.error)) process.exitCode=1;
  } else if (args.includes('--json')) {
    console.log(JSON.stringify(inventory(root)));
  } else {
    const result=inventory(root);
    console.log('Local source inventory. References and effects are static hints. Dynamic callers need verification.');
    for (const [repo,sha] of Object.entries(result.revisions)) {
      const scripts=result.scripts.filter(n=>n.file.startsWith(repo+'/'));
      console.log(repo,sha.slice(0,12),scripts.length,'files,',scripts.filter(n=>n.kind==='workflow').length,'workflows');
    }
    if (result.missing.length) console.log('Missing checkouts:',result.missing.join(', '));
    console.log('Unimplemented checks:',result.checks.filter(c=>!c.implemented).map(c=>c.id).join(', '));
    console.log('Identical file groups:',result.identical.length,'Ambiguous references:',result.unresolved.length);
    console.log('Use --json for per-file hashes, possible effects, line references and registered checks.');
  }
}
