// Inspect the published refs directly. Reading refs/remotes alone misses new agent branches.
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

function command(program, args) {
  return execFileSync(program, args, {encoding:'utf8', maxBuffer:32*1024*1024,
    windowsHide:true, stdio:['ignore','pipe','pipe']});
}

export function worktreeEntries(raw) {
  return raw.split('\0\0').filter(Boolean).map(block => {
    const fields = Object.fromEntries(block.split('\0').map(field => {
      const i = field.indexOf(' ');
      return i < 0 ? [field,true] : [field.slice(0,i),field.slice(i+1)];
    }));
    return {path:fields.worktree, revision:fields.HEAD, branch:fields.branch?.replace(/^refs\/heads\//,'') ?? null,
      locked:!!fields.locked, prunable:!!fields.prunable};
  });
}

export function branchState(local, remote, main) {
  const primary = remote.find(ref => ref.name === main);
  if (!primary) throw Error('Missing published default branch');
  return [...new Set([...local,...remote].map(ref => ref.name))].sort().map(name => {
    const checkout = local.find(ref => ref.name === name)?.sha ?? null;
    const published = remote.find(ref => ref.name === name)?.sha ?? null;
    return {name, checkout, published, state:!checkout ? 'remote-only' : !published ? 'local-only'
      : checkout === published ? 'matched' : 'different'};
  });
}

function inspect(root, name) {
  const dir = path.join(root,name);
  if (!fs.existsSync(path.join(dir,'.git'))) return {name,error:'missing checkout'};
  // No fetch, pruning, index refresh or writes to the worktrees.
  const git = (cwd,...args) => command('git',['--no-optional-locks','-C',cwd,...args]);
  let stage = 'local refs';
  const result = {name};
  try {
    const local = git(dir,'for-each-ref','--format=%(refname:strip=2)%09%(objectname)','refs/heads')
      .trim().split(/\r?\n/).filter(Boolean).map(row => {
        const [name,sha] = row.split('\t');
        return {name,sha};
      });
    result.local = local;
    result.stashes = git(dir,'stash','list','--format=%H').trim().split(/\r?\n/).filter(Boolean);
    const shallow = git(dir,'rev-parse','--is-shallow-repository').trim() === 'true';
    stage = 'worktree status';
    result.trees = worktreeEntries(git(dir,'worktree','list','--porcelain','-z'));
    for (const tree of result.trees) {
      tree.changes = tree.prunable ? null : git(tree.path,'status','--porcelain=v1','--no-renames',
        '--untracked-files=all','-z').split('\0').filter(Boolean);
    }
    stage = 'GitHub origin';
    const url = git(dir,'remote','get-url','origin').trim();
    const repo = /^(?:https:\/\/(?:[^/]+@)?github\.com\/|git@github\.com:|ssh:\/\/git@github\.com\/)([\w.-]+\/[\w.-]+?)\/?$/i
      .exec(url)?.[1]?.replace(/\.git$/i,'');
    if (!repo) return {...result,error:'unrecognized GitHub origin'};
    const api = 'repos/'+repo;
    const main = command('gh',['api',api,'--jq','.default_branch']).trim();
    stage = 'published branches';
    const remote = JSON.parse(command('gh',['api',api+'/branches?per_page=100','--paginate','--slurp']))
      .flat().map(ref => ({name:ref.name,sha:ref.commit.sha}));
    const branches = branchState(local,remote,main);
    const head = branches.find(ref => ref.name === main).published;
    for (const branch of branches) {
      if (branch.name === main) continue;
      for (const type of ['checkout','published']) {
        const sha = branch[type];
        if (!sha) continue;
        let merged = null;
        try {
          git(dir,'merge-base','--is-ancestor',sha,head);
          merged = true;
        } catch (error) {
          if (error.status === 1 && !shallow) merged = false;
          else if (type === 'published') {
            // The branch may never have been fetched into this checkout.
            try {
              const status = command('gh',['api',api+'/compare/'+head+'...'+sha+'?per_page=1','--jq','.status']).trim();
              merged = ['identical','behind'].includes(status);
            } catch { /* Leave ancestry unknown when histories cannot be compared. */ }
          }
        }
        branch[type+'Merged'] = merged;
      }
    }
    return {name,repo,main,trees:result.trees,stashes:result.stashes,branches};
  } catch {
    // Subprocess errors can include credentials in the origin or remote diagnostics.
    return {...result,error:'cannot inspect '+stage};
  }
}

export function publication(root,repositories) {
  return repositories.map(name => inspect(root,name));
}

export function summarizePublication(report) {
  const lines = [];
  for (const row of report) {
    if (row.error) { lines.push(row.name+' '+row.error); continue; }
    const main = row.branches.find(ref => ref.name === row.main);
    lines.push([row.name,row.main,main.state,main.published.slice(0,12),row.stashes.length+' stashes'].join(' '));
    for (const tree of row.trees)
      lines.push('  '+(tree.branch ?? 'detached')+' '+(tree.revision?.slice(0,12) ?? 'unborn')+
        ' '+(tree.changes === null ? 'prunable' : tree.changes.length+' changes')+(tree.locked ? ' locked' : '')+' '+tree.path);
    for (const ref of row.branches.filter(ref => ref !== main)) {
      const states = ['checkout','published'].filter(key=>ref[key]).map(key =>
        key+' '+ref[key].slice(0,12)+' '+({true:'merged',false:'unmerged'}[ref[key+'Merged']] ?? 'ancestry unknown'));
      lines.push('  '+ref.name+' '+states.join(', '));
    }
  }
  return lines.join('\n');
}
