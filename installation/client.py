#!/usr/bin/env python3
"""Run the installed modular Engine as the configured human client identity."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

INPUT_ROOTS = {'source': 'LAPLACE_SRC', 'models': 'LAPLACE_MODELS'}


def selected(configuration, release=None):
    profile = json.loads(configuration.read_text())
    if profile.get('schema') != 'laplace.modular-client/v1':
        raise ValueError('Expected a modular Laplace client declaration')
    installation = Path(profile['installation'])
    if not installation.is_absolute():
        raise ValueError('Client installation path must be absolute')
    host = json.loads(installation.read_text())
    if host.get('schema') != 'laplace.modular-installation/v1':
        raise ValueError('Client does not select an installed modular runtime')
    if host['host'].split('.')[0].lower() != socket.gethostname().split('.')[0].lower():
        raise ValueError('The selected installed modular runtime belongs to another host')
    role = profile['role']
    if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,62}', role):
        raise ValueError('Invalid client database identity')
    if role == host.get('role'):
        raise ValueError('The human client requires its own database identity, not the MCP peer identity')
    work = Path(profile['work'])
    if not work.is_absolute() or '..' in work.parts or work == Path('/'):
        raise ValueError('Client work directory must be absolute')
    for key in ('prefix', 'state', 'pgdata'):
        if key not in host:
            continue
        protected = Path(host[key]).resolve()
        if work.resolve().is_relative_to(protected) or protected.is_relative_to(work.resolve()):
            raise ValueError('Client work directory overlaps installed runtime or database state')
    data = Path(profile['data'])
    if not data.is_absolute() or '..' in data.parts:
        raise ValueError('Client data directory must be absolute')
    if not data.is_dir():
        raise ValueError('Missing declared client data directory: ' + str(data))
    release = Path(release).resolve(strict=True) if release is not None else (
        Path(host['release']).resolve(strict=True) if host.get('release') else (Path(host['prefix']) / 'current').resolve(strict=True))
    if not release.is_relative_to(Path(host['prefix']).resolve()):
        raise ValueError('Release is outside the declared installation')
    package = json.loads((release / 'package.json').read_text())
    if package.get('schema') != 'laplace.modular-package/v1':
        raise ValueError('Selected release is not a modular Laplace package')
    executable = release / ('bin/laplace.exe' if os.name == 'nt' else 'bin/laplace')
    if not executable.is_file():
        raise ValueError('Installed Engine is missing: ' + str(executable))
    def conn(value):
        return "'" + str(value).replace('\\', '\\\\').replace("'", "\\'") + "'"
    target = {'host': host['socket'], 'port': host['port'], 'dbname': host['database'], 'user': role}
    options = profile.get('connection', {})
    if set(options) - {'hostaddr', 'sslmode', 'sslrootcert', 'passfile', 'connect_timeout', 'require_auth'}:
        raise ValueError('Unsupported client connection option; passwords belong in the credential store')
    target.update(options)
    authentication = options.get('require_auth')
    if authentication is not None:
        if authentication != 'sspi' or os.name != 'nt':
            raise ValueError('Explicit client authentication must be Windows SSPI')
        if host['socket'].lower() not in {socket.gethostname().lower(), 'localhost', '127.0.0.1', '::1'}:
            raise ValueError('SSPI client selection requires the local Windows database')
    if os.name == 'nt' and target.get('sslmode') != 'verify-full':
        raise ValueError('The Windows network client requires full database certificate verification')
    connection = ' '.join(key + '=' + conn(value) for key, value in target.items())
    environment = {
        'LAPLACE_CONNINFO': connection, 'LAPLACE_TIER0': str(release / 'share/prepared/tier0.bin'),
        'LAPLACE_FLAGS': str(release / 'share/prepared/tier0.flags'),
        'LAPLACE_HIGHWAY': str(release / 'share/prepared/tier0.highway'),
        'LAPLACE_GRAMMARS': str(release / 'share/grammars'), 'LAPLACE_UCD': host['ucd'],
        'LAPLACE_WORK': str(work), 'LAPLACE_DATA': str(data), 'LAPLACE_ENGINE': str(executable),
        'LAPLACE_RECIPES': str(release / 'share/recipes'),
        'LAPLACE_MANIFEST': str(release / 'share/manifest'),
        'LAPLACE_FIRMWARE': str(release / 'share/firmware/program.firmware'),
        'OMP_NUM_THREADS': str(host['threads']), 'MKL_NUM_THREADS': '1', 'LAPLACE_BATCH_MB': str(host['batch_mb']),
    }
    inputs = {}
    for key, variable in INPUT_ROOTS.items():
        if key not in profile:
            continue
        path = Path(profile[key])
        if not path.is_absolute() or '..' in path.parts or any(c in str(path) for c in '\r\n\0'):
            raise ValueError('Client input root must be absolute: ' + key)
        # Inputs may be absent on this machine. The recipe estate reports that
        # source as absent; unrelated sources and commands remain usable.
        inputs[key] = str(path)
        environment[variable] = str(path)
    if authentication == 'sspi':
        environment['LAPLACE_DATABASE_AUTHENTICATION'] = 'sspi'
    return executable, environment, {'implementation': 'laplace', 'configuration': str(configuration),
        'installation': str(installation), 'release': str(release), 'executable': str(executable),
        'database_host': host['socket'], 'database': host['database'], 'database_role': role,
        'work': str(work), 'data': str(data), 'inputs': inputs, 'revisions': package['revisions']}


def verify_native_client(configuration, *, configure_database=False):
    """Check the native JSON selection against the host declaration before switching."""
    executable, settings, expected = selected(configuration)
    if configure_database:
        require_local_database(expected['database_host'])
    env = process_environment({key: settings[key] for key in
                               ('OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'LAPLACE_DATABASE_AUTHENTICATION')
                               if key in settings})
    env['LAPLACE_CONFIG'] = str(configuration)
    if os.name == 'nt':
        env['PATH'] = str(Path(os.environ['SystemRoot']) / 'System32')
    programs = {'laplace': executable}
    if 'Laplace-MCP' in expected['revisions']:
        programs['lpm'] = executable.with_name('lpm' + executable.suffix)
    verify_selection(programs, env, settings, expected)
    verify_engine(executable, env, configure_database=configure_database, database_host=expected['database_host'])
    mcp = (verify_mcp(executable, env, database=expected['database']) if 'lpm' in programs
           else {'status': 'not_packaged'})
    return programs, settings['OMP_NUM_THREADS'], mcp


def verify_selection(programs, env, settings, expected):
    for name, program in programs.items():
        probe = subprocess.run([str(program), '--where'], env=env, text=True, capture_output=True, timeout=15)
        if probe.returncode:
            raise ValueError(f'{name} rejected the selected installation: {probe.stderr.strip()}')
        state = json.loads(probe.stdout)
        if state['implementation'] != name:
            raise ValueError(f'Wrong installed program for {name}')
        for key in ('database_host', 'database', 'database_role'):
            if state[key] != expected[key]:
                raise ValueError(f'{name} selected another {key}')
        for key in ('configuration', 'installation', 'release', 'work', 'data'):
            if Path(state[key]).resolve() != Path(expected[key]).resolve():
                raise ValueError(f'{name} selected another {key}')
        for key, path in expected['inputs'].items():
            if Path(state['inputs'][key]).resolve() != Path(path).resolve():
                raise ValueError(f'{name} selected another {key} input')
        for key in ('tier0', 'flags', 'highway', 'recipes', 'manifest', 'grammars', 'firmware', 'engine'):
            if Path(state['resolved'][key]).resolve(strict=True) != Path(settings['LAPLACE_' + key.upper()]).resolve(strict=True):
                raise ValueError(f'{name} selected another {key} resource')
        chess = Path(settings['LAPLACE_TIER0']).with_suffix('.chess')
        if Path(state['resolved']['chess']).resolve(strict=True) != chess.resolve(strict=True):
            raise ValueError(f'{name} selected another chess resource')


def require_local_database(database_host):
    if not database_host or database_host.lower() != socket.gethostname().lower():
        raise ValueError('Only a host-local deployment can select server cache paths')


def verify_engine(executable, environment, *, configure_database=False, database_host=None):
    if configure_database:
        require_local_database(database_host)
    operations = ([['deploy', '--configure-server-cache']] if configure_database else [])
    operations += [['text', 'Laplace'], ['status'], ['sources']]
    for operation in operations:
        # Deploy owns a transaction through binding checks and COMMIT. Killing
        # its client during a backfill leaves locks held until PostgreSQL
        # detects the disconnect. The server enforces its own lock and
        # statement timeouts. Only the three readback probes use this timer.
        timeout = None if operation[0] == 'deploy' else 120
        verification = subprocess.run([str(executable), *operation], env=environment,
                                      capture_output=True, text=True, timeout=timeout)
        if verification.returncode:
            raise ValueError('Installed modular Engine ' + operation[0] + ' failed: ' +
                             (verification.stderr or verification.stdout).strip())
        if operation == ['sources'] and verification.stderr.strip():
            raise ValueError('Installed recipe resources failed: ' + verification.stderr.strip())
        if operation == ['status'] and not artifacts_agree(verification.stdout):
            raise ValueError('Installed modular database must match both Engine artifact fingerprints: ' + verification.stdout.strip())


def artifacts_agree(status):
    """`laplace status` read by section: each artifact is a header (`tier 0     <path>`, `highway    <path>`,
    `chess      <path>`) followed by its indented lines. Tier 0 and highway must each be the same as this Engine's,
    and nothing may differ; other caches (the chess perf-cache) are compared by status itself, which says DIFFERS."""
    sections, current = {}, None
    for line in status.splitlines():
        if line and not line[0].isspace():
            current = line.split('  ')[0].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line.strip())
    return 'DIFFERS' not in status and all("the same as this engine's" in sections.get(name, ())
                                           for name in ('tier 0', 'highway'))


def verify_mcp(executable, environment, *, database):
    """Verify composition and SQL readback through the installed native server."""
    mcp = executable.with_name('lpm.exe' if os.name == 'nt' else 'lpm')
    if not mcp.is_file():
        raise ValueError('Installed modular MCP is missing: ' + str(mcp))
    messages = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-03-26', 'capabilities': {},
            'clientInfo': {'name': 'laplace-installation', 'version': '1'}}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
         'params': {'name': 'text', 'arguments': {'input': 'Laplace'}}},
        {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
         'params': {'name': 'ingest_status', 'arguments': {'source': '__laplace_installation_readback__'}}},
    ]
    result = subprocess.run([str(mcp), 'mcp'], input=''.join(json.dumps(message) + '\n' for message in messages),
                            env=environment, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError('Installed modular MCP failed: ' + result.stderr.strip())
    replies = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if len(replies) != 4 or [reply.get('id') for reply in replies] != [1, 2, 3, 4] or any('error' in reply for reply in replies):
        raise ValueError('Installed modular MCP did not complete initialization, discovery, text and database readback')
    if replies[0].get('result', {}).get('serverInfo', {}).get('name') != 'laplace':
        raise ValueError('Installed modular MCP identified another server')
    tools = {tool['name'] for tool in replies[1].get('result', {}).get('tools', [])}
    call = replies[2].get('result', {})
    text = [item.get('text', '') for item in call.get('content', []) if item.get('type') == 'text']
    if not {'text', 'ingest_status', 'recipe_plan'}.issubset(tools) or call.get('isError') or not any(value.strip() for value in text):
        raise ValueError('Installed modular MCP discovery or text tool failed')
    readback = replies[3].get('result', {})
    try:
        values = [json.loads(item['text']) for item in readback.get('content', []) if item.get('type') == 'text']
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError('Installed modular MCP database readback is invalid') from error
    if (readback.get('isError') or len(values) != 1 or not isinstance(values[0], dict)
            or values[0].get('error') or values[0].get('database') != database
            or not isinstance(values[0].get('sources'), list)
            or not isinstance(values[0].get('activity'), list)):
        raise ValueError('Installed modular MCP could not read the selected database: ' + database)
    return {'initialize': 'passed', 'tools': len(tools), 'text': 'passed',
            'database_readback': 'passed', 'database': database, 'executable': str(mcp)}


def process_environment(environment):
    # The named client controls selection; do not inherit another implementation's
    # LAPLACE_* values from a developer shell. libpq uses the human's own credential store.
    # Code-search settings configure what code_search reads and how far it walks, not the
    # selected Engine or database. Keep the MCP host's explicit search settings.
    inherited = {k: v for k, v in os.environ.items()
                 if not k.startswith('LAPLACE_') or k.startswith('LAPLACE_CODE_')
                 or k == 'LAPLACE_DB_POOL_SIZE'}
    if environment.get('LAPLACE_DATABASE_AUTHENTICATION') == 'sspi':
        inherited = {k: v for k, v in inherited.items() if not k.upper().startswith('PG')}
    # Intel's explicit affinity selection takes precedence; do not also request
    # the contradictory OpenMP binding setting inherited from a developer shell.
    if inherited.get('KMP_AFFINITY'):
        inherited.pop('OMP_PROC_BIND', None)
    return {**inherited, **environment}


def run_client(configuration, release=None):
    executable, environment, description = selected(configuration, release)
    if sys.argv[1:] == ['--where']:
        print(json.dumps(description, indent=2))
        return
    if sys.argv[1:2] == ['mcp']:
        lpm = executable.with_name('lpm.exe' if os.name == 'nt' else 'lpm')
        if lpm.is_file():
            executable = lpm
            args = sys.argv[1:] if len(sys.argv) == 2 else sys.argv[2:]
            Path(environment['LAPLACE_WORK']).mkdir(parents=True, exist_ok=True)
            if os.name == 'nt':
                sys.exit(subprocess.run([str(executable), *args], env=process_environment(environment)).returncode)
            os.execve(executable, [str(executable), *args], process_environment(environment))
    Path(environment['LAPLACE_WORK']).mkdir(parents=True, exist_ok=True)
    if os.name == 'nt':
        sys.exit(subprocess.run([str(executable), *sys.argv[1:]], env=process_environment(environment)).returncode)
    os.execve(executable, [str(executable), *sys.argv[1:]], process_environment(environment))


def main():
    configuration = Path(os.environ.get('LAPLACE_CLIENT_CONFIG') or
                         str(Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'laplace/client.json'))
    run_client(configuration)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        print('laplace: ' + str(error), file=sys.stderr)
        sys.exit(1)
