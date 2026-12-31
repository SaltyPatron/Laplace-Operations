"""Resolve a component set for staging. Coalesce successful component dispatches
without making one component wait for an unrelated, unqualified main revision.
Staging records this set only after installation, compatibility and live reads."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

COMPONENTS = {'native': 'Laplace-Native', 'postgres': 'Laplace-postgres', 'engine': 'Laplace-Engine', 'mcp': 'Laplace-MCP', 'uci': 'Laplace-UCI', 'ui': 'Laplace-UI', 'salty_suite': 'Salty-Suite'}
LOCK = Path(__file__).resolve().parents[2] / 'components.lock.tsv'
DISPATCH_WORKFLOWS = {
    'native': 'laplace.yml', 'postgres': 'laplace.yml', 'engine': 'laplace.yml',
    'mcp': 'laplace.yml', 'uci': 'build.yml', 'ui': 'laplace.yml',
}

# Keep the trigger and the content key in agreement (tests/dependency-revisions.py).
# The lock's component SHAs are separate inputs. A lock commit or an inventory
# change cannot invalidate the runtime that produced the receipt.
EXCLUDED = (
    '.github/**', '**/*.md', 'tests/**', 'audit/**', 'acceptance/**', 'agents/**',
    'laplace-ops', 'storage/**', 'storage.sh', 'installation/storage.py', 'installation/database-storage.py',
    'secrets/enroll-delivery.py',
    'verify-admitted-data.py', 'sql/verify-admitted-data.sql',
    '**/*.ps1', 'installation/package-windows-client.py', 'installation/windows_packages.py', 'installation/artifact_store.py',
    'installation/host-locks.py', 'installation/hart-desktop-*.json',
    'development/installation.json', 'components.lock.tsv',
)


def runtime_key(root=LOCK.parent):
    entries = subprocess.check_output(['git', '-C', str(root), 'ls-files', '--stage', '-z', '--', '.',
                                       *(':(exclude,glob)' + pattern for pattern in EXCLUDED)])
    if not entries:
        raise ValueError('No deployment inputs in checkout')
    return hashlib.sha256(entries).hexdigest()


def installed_revisions(record):
    # The receipt is operator data, never shell input. Read old receipts too.
    pairs = [item.split('=', 1) for item in record.split()]
    values = dict(pairs)
    keys = {'operations', *COMPONENTS}
    if (len(values) != len(pairs) or set(values) - {'inputs'} != keys or
            ('inputs' in values and not re.fullmatch('[0-9a-f]{64}', values['inputs'])) or
            any(not re.fullmatch('[0-9a-f]{40}', values[key]) for key in keys)):
        raise ValueError('Invalid installed revision receipt')
    return {key: values[key] for key in sorted(keys)}


def delivery_key(revisions):
    return ' '.join(f'{key}={revisions[key]}' for key in ('inputs', *COMPONENTS))


def verify_selection(prefix, record):
    """Check the selected modular entry points even when a deployment was skipped."""
    revisions = installed_revisions(record)
    current = prefix / 'current'
    release = current.resolve(strict=True)
    if not current.is_symlink() or release.parent != (prefix / 'releases').resolve(strict=True):
        raise ValueError('Modular selection is outside the declared installation')
    package = json.loads((release / 'package.json').read_text())
    identity = hashlib.sha256(json.dumps(package, sort_keys=True).encode()).hexdigest()
    if package.get('schema') != 'laplace.modular-package/v1' or identity != release.name:
        raise ValueError('Selected modular package identity differs')
    expected = {COMPONENTS[key]: revisions[key] for key in ('native', 'engine', 'mcp')}
    expected['Laplace-Operations'] = revisions['operations']
    if package['revisions'] != expected:
        raise ValueError('Selected modular revisions differ from deployment: ' + str(package['revisions']))
    native = package.get('native_config') == 'laplace.config/v1'
    support = ('.runtime-lease',) if native else ('libexec/laplace', 'libexec/lpm')
    for name in ('bin/laplace', 'bin/lpm', *support, 'share/firmware/program.firmware', 'share/manifest/banks.tsv'):
        path = release / name
        if not path.resolve(strict=True).is_relative_to(release):
            raise ValueError('Modular file outside the selected release: ' + name)
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            if native and name.startswith('bin/') and stream.peek(4)[:4] != b'\x7fELF':
                raise ValueError('Expected a native executable: ' + name)
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != package['files'].get(name):
            raise ValueError('Installed modular file differs: ' + name)
    if current.resolve(strict=True) != release:
        raise ValueError('Modular selection changed during readback')
    return revisions


def selected_revisions(record):
    manifest = subprocess.check_output([sys.executable, '-B', LOCK.parent / 'installation/modular.py',
                                        'select'], text=True).strip()
    if not manifest:
        raise ValueError('Staging has no modular runtime declaration')
    return verify_selection(Path(json.loads(Path(manifest).read_text())['prefix']), record)


def dispatched(repo, key, revision, request):
    # A green workflow with its deploy job skipped (e.g. Engine test-only
    # changes) is not an instruction to install. Only a completed dispatch
    # can have been displaced from the single pending slot.
    path = '.github/workflows/' + DISPATCH_WORKFLOWS[key]
    runs = request(f'/repos/{repo}/actions/runs?head_sha={revision}&per_page=100')['workflow_runs']
    for run in runs:
        if (run['head_sha'] == revision and run['head_branch'] == 'main' and run['path'] == path
                and run['event'] == 'push' and run['conclusion'] == 'success'):
            jobs = request(f'/repos/{repo}/actions/runs/{run["id"]}/jobs?per_page=100')['jobs']
            if any(job['name'] == 'deploy' and job['conclusion'] == 'success' for job in jobs):
                return True
    return False


def read_lock(path=LOCK):
    return parse_lock(Path(path).read_text())


def parse_lock(text):
    revisions = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        fields = line.split('\t')
        if (len(fields) != 3 or fields[0] not in COMPONENTS or COMPONENTS[fields[0]] != fields[1]
                or fields[0] in revisions or not re.fullmatch(r'[0-9a-f]{40}', fields[2])):
            raise ValueError('Invalid version lock row: ' + line)
        revisions[fields[0]] = fields[2]
    if set(revisions) != set(COMPONENTS):
        raise ValueError('The version lock must name every component once: ' + ', '.join(sorted(COMPONENTS)))
    return revisions


def write_lock(revisions, path=LOCK):
    """Rewrite the lock's rows with revisions, keeping its header; True when anything changed."""
    if set(revisions) != set(COMPONENTS) or not all(re.fullmatch(r'[0-9a-f]{40}', v) for v in revisions.values()):
        raise ValueError('A lock names every component by a full commit')
    text = Path(path).read_text()
    header = [line for line in text.splitlines() if line.startswith('#')]
    rows = [f'{key}\t{name}\t{revisions[key]}' for key, name in COMPONENTS.items()]
    updated = '\n'.join(header + rows) + '\n'
    if updated == text:
        return False
    Path(path).write_text(updated)
    return True


def resolve(owner, event_name, event, request, lock):
    if not re.fullmatch(r'[A-Za-z0-9-]+', owner):
        raise ValueError('Invalid repository owner')
    payload = event.get('client_payload', {}) if event_name == 'repository_dispatch' else {}
    repository, triggering_sha = payload.get('repository'), payload.get('sha')
    inputs = event.get('inputs', {}) if event_name == 'workflow_dispatch' else {}
    pinned_engine = inputs.get('engine_revision')
    advance = str(inputs.get('advance', '')).lower() == 'true'
    if pinned_engine:
        repository, triggering_sha = f'{owner}/Laplace-Engine', pinned_engine
    if event_name == 'repository_dispatch' or pinned_engine:
        if repository not in [f'{owner}/{name}' for name in COMPONENTS.values()]:
            raise ValueError('Dispatch must name a declared component repository')
        if not isinstance(triggering_sha, str) or not re.fullmatch(r'[0-9a-f]{40}', triggering_sha):
            raise ValueError('Dispatch must identify a full commit SHA')
    revisions = {}
    for key, name in COMPONENTS.items():
        repo = f'{owner}/{name}'
        coalesce = event_name == 'repository_dispatch' and key in DISPATCH_WORKFLOWS
        if repo == repository or advance or coalesce:
            main = request(f'/repos/{repo}/commits/main')['sha']
            if not re.fullmatch(r'[0-9a-f]{40}', main):
                raise ValueError('GitHub returned an invalid main revision')
        if repo == repository:
            comparison = request(f'/repos/{repo}/compare/{triggering_sha}...{main}')
            if comparison['status'] not in ('ahead', 'identical'):
                raise ValueError('Triggering revision is not in the component main history')
            # A dispatch delivered after a later revision of the same component was verified does not move it back.
            candidate = triggering_sha
        elif advance or (coalesce and main != lock[key] and dispatched(repo, key, main, request)):
            candidate = main
        else:
            candidate = lock[key]
        if candidate != lock[key]:
            status = request(f'/repos/{repo}/compare/{lock[key]}...{candidate}')['status']
            if status == 'behind':
                candidate = lock[key]
            elif status != 'ahead':
                raise ValueError(f'{repo} revision does not descend from the verified lock')
        revisions[key] = candidate
    return revisions


def verified_native_run(owner, revision, request):
    return int(subprocess.check_output(['bash', Path(__file__).resolve().parents[2] / 'native-inputs.sh',
                                       'resolve', owner, revision], text=True).strip())


def qualify_engine(owner, revision, request, mutate, sleep=time.sleep, attempts=480):
    if not re.fullmatch(r'[A-Za-z0-9-]+', owner) or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Invalid Engine repository or revision')
    repository = f'/repos/{owner}/Laplace-Engine'
    workflow = repository + '/actions/workflows/laplace.yml'
    state = request(workflow)['state']
    print(f'Engine workflow state: {state}', flush=True)
    if state in ('disabled_manually', 'disabled_inactivity'):
        mutate(workflow + '/enable', 'PUT', None)
    elif state != 'active':
        raise ValueError('Engine workflow cannot run: ' + state)
    dispatched = False
    rerun_of = None  # (run id, attempt) whose failed jobs were run again once
    for _ in range(attempts):
        runs = request(repository + f'/actions/runs?head_sha={revision}&per_page=100')['workflow_runs']
        runs = [run for run in runs if run.get('head_sha') == revision
                and run.get('head_branch') == 'main' and run.get('path') == '.github/workflows/laplace.yml'
                and run.get('event') in ('push', 'workflow_dispatch')]
        if runs:
            run = max(runs, key=lambda item: item['id'])
            jobs = request(repository + f'/actions/runs/{run["id"]}/jobs?per_page=100')['jobs']
            engine = next((job for job in jobs if job['name'] == 'engine'), None)
            if engine and engine.get('conclusion') == 'success':
                print(f'Engine {revision} qualified: {run["html_url"]}', flush=True)
                return run['id']
            finished = (engine and engine.get('status') == 'completed') or run.get('status') == 'completed'
            # Engine cancels a run when a later push supersedes it: a cancelled run tested nothing, so it neither
            # qualifies the revision nor fails it. The revision is run again while it is still main.
            cancelled = 'cancelled' in ((engine or {}).get('conclusion'), run.get('conclusion'))
            attempt = run.get('run_attempt', 1)
            if rerun_of and rerun_of[0] == run['id'] and attempt <= rerun_of[1]:
                sleep(10)  # the rerun requested below has not started yet
                continue
            if finished and not cancelled:
                # A failure can be transient (a sibling's run not finished, a host lock): run the failed jobs once more.
                if rerun_of is None:
                    mutate(repository + f'/actions/runs/{run["id"]}/rerun-failed-jobs', 'POST', None)
                    print(f'Engine {revision} failed attempt {attempt} ({run["html_url"]}); running its failed jobs again',
                          flush=True)
                    rerun_of = (run['id'], attempt)
                    sleep(10)
                    continue
                raise ValueError(f'Engine build/test qualification failed (attempt {attempt}, after one rerun): '
                                 + run['html_url'])
            if cancelled and not dispatched:
                runs = []
        if not runs and not dispatched:
            if request(repository + '/commits/main')['sha'] != revision:
                # A later push superseded it (its run cancelled or never started): that push's own deployment
                # follows; this one has nothing to deploy.
                print(f'Engine {revision} is superseded on main and has no run of its own; this deployment yields',
                      flush=True)
                return None
            mutate(workflow + '/dispatches', 'POST', {'ref': 'main'})
            print(f'Dispatched required Engine build/tests for {revision}', flush=True)
            dispatched = True
        sleep(10)
    raise TimeoutError('Timed out waiting for Engine build/tests: ' + revision)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == 'preview':
        # Replay selection against real workflow results with gh, without
        # dispatching a build, changing the lock or downloading any artifact.
        owner, component = sys.argv[2].split('/')
        if not re.fullmatch(r'[A-Za-z0-9-]+', owner) or component not in COMPONENTS.values():
            raise ValueError('Expected owner/component')
        def query(path):
            return json.loads(subprocess.check_output(['gh', 'api', path], text=True))
        event = {'client_payload': {'repository': sys.argv[2], 'sha': sys.argv[3]}}
        print(json.dumps(resolve(owner, 'repository_dispatch', event, query, published_lock(owner)), indent=2))
        return
    if len(sys.argv) == 3 and sys.argv[1] == 'verify-selection':
        selected_revisions(sys.argv[2])
        return
    if sys.argv[1:] == ['installed']:
        record = Path(os.environ['LAPLACE_WORK']) / 'deployed-revisions'
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            for key, sha in selected_revisions(record.read_text()).items():
                print(f'{key}={sha}', file=output)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == 'write-lock':
        # write-lock native=SHA postgres=SHA engine=SHA mcp=SHA: the set this deployment verified
        changed = write_lock(dict(argument.split('=', 1) for argument in sys.argv[2:]))
        print('version lock ' + ('advanced' if changed else 'unchanged'))
        return
    token = os.environ['GH_TOKEN']
    def request(path, method='GET', body=None):
        req = urllib.request.Request('https://api.github.com' + path, method=method,
            data=json.dumps(body).encode() if body is not None else None, headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
            'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return json.load(response) if response.status != 204 else {}
        except urllib.error.HTTPError as error:
            raise RuntimeError(f'GitHub {method} {path}: HTTP {error.code}: '
                               + error.read().decode(errors='replace')[:2000]) from error
    if len(sys.argv) == 3 and sys.argv[1] == 'qualify-engine':
        qualified = qualify_engine(os.environ['GITHUB_REPOSITORY_OWNER'], sys.argv[2], request, request)
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
                output.write(f'superseded={"true" if qualified is None else "false"}\n')
        return
    owner = os.environ['GITHUB_REPOSITORY_OWNER']
    baseline = published_lock(owner)
    revisions = resolve(owner, os.environ['GITHUB_EVENT_NAME'],
        json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), request, baseline)
    revisions['locked'] = str(revisions == baseline).lower()
    revisions['native_run'] = verified_native_run(os.environ['GITHUB_REPOSITORY_OWNER'], revisions['native'], request)
    revisions['inputs'] = runtime_key()
    revisions['key'] = delivery_key(revisions)
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        for key, sha in revisions.items():
            output.write(f'{key}={sha}\n')
    print(json.dumps(revisions, indent=2))


def published_lock(owner):
    # A run can wait behind a promotion. Its event checkout can predate the
    # very lock that promotion just advanced.
    return parse_lock(subprocess.check_output(['gh', 'api', '-H', 'Accept: application/vnd.github.raw',
        f'repos/{owner}/Laplace-Operations/contents/components.lock.tsv?ref=main'], text=True))


if __name__ == '__main__':
    main()
