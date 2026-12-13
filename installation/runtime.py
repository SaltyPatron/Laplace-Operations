#!/usr/bin/env python3
"""Locate product runtime sources for setup, credential refresh and host repair."""
import importlib.util
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def runtime_file(name, config):
    repository = Path(config.get('LAPLACE_MONOREPO') or
                      Path(config.get('LAPLACE_SRC') or ROOT.parent) / 'Laplace')
    source = repository / 'deploy/linux/runtime' / name
    if not repository.is_absolute() or not source.is_file():
        raise ValueError('Update the declared Laplace checkout. Runtime installer missing: ' + str(source))
    return source


def selection(machine_file=None, defaults=None):
    spec = importlib.util.spec_from_file_location('machine', ROOT / 'machine-env.py')
    machine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(machine)
    path = machine_file or Path(os.environ.get('LAPLACE_MACHINE_ENV') or '/etc/laplace/machine.env')
    declared = machine.resolve(path, os.environ, explicit=machine_file is None and bool(os.environ.get('LAPLACE_MACHINE_ENV')))
    return {**(defaults or {}), **declared, **{k: v for k, v in os.environ.items() if v}}


def main():
    config = selection()
    if sys.argv[1:] == ['--print-database-sync']:
        print(runtime_file('database-sync.py', config))
        return
    installer = runtime_file('install.py', config)
    os.execv(sys.executable, [sys.executable, str(installer), *sys.argv[1:]])


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
