#!/usr/bin/env python3
"""Install the modular operator command without a runner checkout or sudo."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile


def owns_launcher(command, configuration):
    with command.open('rb') as stream:
        header = stream.read(4096).decode('utf-8', errors='replace')
    return (header.startswith(('@echo off', '#!/bin/sh')) and 'LAPLACE_CONFIG=' in header
            and str(configuration) in header and 'lpm' in header)


def launcher(configuration, programs, threads, name):
    """Only select the executable and client file. Native code reads all settings."""
    if not threads.isdecimal() or int(threads) < 1:
        raise ValueError('Invalid installed thread count')
    if os.name == 'nt':
        def quoted(path):
            return str(path).replace('%', '%%')
        lines = ['@echo off', 'setlocal DisableDelayedExpansion', 'rem Laplace modular client',
                 f'if not defined LAPLACE_CONFIG set "LAPLACE_CONFIG={quoted(configuration)}"',
                 f'set "OMP_NUM_THREADS={threads}"', 'set "MKL_NUM_THREADS=1"']
        if name == 'laplace' and 'lpm' in programs:
            lines.append('if "%~1"=="mcp" goto mcp')
        lines.extend([f'"{quoted(programs[name])}" %*', 'exit /b %errorlevel%'])
        if name == 'laplace' and 'lpm' in programs:
            lines.extend([':mcp', f'"{quoted(programs["lpm"])}" %*', 'exit /b %errorlevel%'])
        return '\n'.join(lines) + '\n'
    from shlex import quote
    lines = ['#!/bin/sh', 'set -eu',
             'if [ -z "${LAPLACE_CONFIG:-}" ]; then export LAPLACE_CONFIG=' + quote(str(configuration)) + '; fi',
             f'export OMP_NUM_THREADS={threads} MKL_NUM_THREADS=1']
    if name == 'laplace' and 'lpm' in programs:
        lines.append('if [ "${1:-}" = mcp ]; then exec ' + quote(str(programs['lpm'])) + ' "$@"; fi')
    lines.append('exec ' + quote(str(programs[name])) + ' "$@"')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installation', type=Path, required=True)
    parser.add_argument('--role', required=True, help='Existing human database identity; never the MCP OS peer role')
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--journal-database', help='Application database on the selected substrate host')
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--source', type=Path, help='Source checkout estate read by workspace-code recipes')
    parser.add_argument('--models', type=Path, help='Local model estate read by tokenizer recipes; no download')
    parser.add_argument('--command', type=Path, required=True)
    parser.add_argument('--connection', type=Path, help='JSON with non-secret libpq TLS/address options; credentials remain in the user store')
    parser.add_argument('--configure-database', action='store_true', help='Host deployment only: select installed server caches before compatibility verification')
    parser.add_argument('--configuration', type=Path,
                        default=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'laplace/client.json')
    args = parser.parse_args()
    for path in (args.installation, args.work, args.data, args.command, args.configuration):
        if not path.is_absolute() or '..' in path.parts or path == Path('/'):
            parser.error('Installation, work, command and configuration paths must be absolute')
    profile = {'schema': 'laplace.modular-client/v1', 'installation': str(args.installation),
               'role': args.role, 'work': str(args.work), 'data': str(args.data)}
    if args.journal_database:
        profile['journal_database'] = args.journal_database
    for key in ('source', 'models'):
        value = getattr(args, key)
        if value is not None:
            profile[key] = str(value)
    if args.connection:
        profile['connection'] = json.loads(args.connection.read_text())
    source = Path(__file__).with_name('client.py')
    spec = importlib.util.spec_from_file_location('client', source)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    args.configuration.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=args.configuration.parent,
                                     prefix='.client-', suffix='.json', delete=False) as stream:
        candidate = Path(stream.name)
        stream.write(json.dumps(profile, indent=2) + '\n')
    pending = {}
    try:
        programs, threads, mcp_verification = client.verify_native_client(
            candidate, configure_database=args.configure_database)
        if args.configuration.exists() and json.loads(args.configuration.read_text()).get('schema') != profile['schema']:
            raise ValueError('Refusing to replace a configuration belonging to another application')
        if os.name == 'nt' and args.command.suffix.lower() != '.cmd':
            raise ValueError('The Windows installed command must end in .cmd')
        args.command.parent.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            # Follow the deployment pointer on each invocation. The package's
            # lease launcher resolves it once before starting the executable.
            host = json.loads(args.installation.read_text())
            root = Path(host['release']) if host.get('release') else Path(host['prefix']) / 'current'
            programs = {name: root / 'bin' / name for name in programs}
        for name in programs:
            command = args.command if name == 'laplace' else args.command.with_name('lpm' + args.command.suffix)
            if name == 'lpm' and (command.is_symlink() or
                                  (command.exists() and not owns_launcher(command, args.configuration))):
                raise ValueError('Refusing to replace an unrelated MCP command: ' + str(command))
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=command.parent,
                                             prefix='.laplace-', delete=False) as stream:
                pending[command] = Path(stream.name)
                stream.write(launcher(args.configuration, programs, threads, name))
            pending[command].chmod(0o755)
        os.replace(candidate, args.configuration)
        for command, temp in pending.items():
            os.replace(temp, command)
    finally:
        candidate.unlink(missing_ok=True)
        for temp in pending.values():
            temp.unlink(missing_ok=True)
    print('Installed modular command: ' + str(args.command))
    print('Installed MCP acceptance: ' + json.dumps(mcp_verification))
    subprocess.run([str(args.command), '--where'], check=True, timeout=10)


if __name__ == '__main__':
    main()
