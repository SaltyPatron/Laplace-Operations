"""Run the PostgreSQL attestation regression on an isolated desktop database.

Pass --candidate PATH to test an ABI-compatible built module alongside the
installed extension's schema. Only the fresh database's function bindings
change. A new backend runs the regression after rebinding.
"""
import argparse
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "acceptance"))
from installed_parity import desktop, sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, help="Laplace-postgres CMake binary directory")
    args = parser.parse_args()
    config = desktop()
    if config["host"].lower() != socket.gethostname().split(".")[0].lower():
        raise ValueError("Expected local PostgreSQL")
    tests = ROOT.parent / "Laplace-postgres/tests"
    fixture = (tests / "sql/attestation.sql").read_text(encoding="utf8")
    expected = (tests / "expected/attestation.out").read_text(encoding="utf8").splitlines()[1:]
    db = "lp_check_attestation_" + uuid.uuid4().hex
    env = dict(os.environ, **config["connection"], PGCLIENTENCODING="UTF8")
    candidate = None
    if args.candidate:
        directory = args.candidate.resolve(strict=True)
        module = (directory / "extension/laplace_module.txt").read_text().strip()
        if not re.fullmatch("laplace_[0-9a-f]+", module):
            raise ValueError("Invalid build module index")
        candidate = (directory / (module + ".dll")).resolve(strict=True)
        if candidate.parent != directory or sha256(candidate) != sha256(directory / "laplace.dll"):
            raise ValueError("Build module and indexed module disagree")
        print(module, sha256(candidate), flush=True)

    def sql(name, script):
        cmd = [str(config["psql"]), "-XwAtq", "-v", "ON_ERROR_STOP=1", "-h", config["address"],
               "-p", str(config["port"]), "-U", config["role"], "-d", name, "-f", "-"]
        if candidate:
            cmd += ["-v", "module=" + candidate.with_suffix("").as_posix()]
        result = subprocess.run(cmd, env=env, text=True, encoding="utf8", input=script,
                                capture_output=True, timeout=180)
        if result.returncode:
            raise RuntimeError(result.stderr[-1500:])
        return result.stdout.strip()

    sql("postgres", f'CREATE DATABASE "{db}" TEMPLATE template0;')
    try:
        sql(db, "CREATE EXTENSION postgis; CREATE EXTENSION laplace; SELECT laplace_ensure_stage();")
        if candidate:
            # Use the same rebinding entry point as Reset-PgExtensionPaths.ps1.
            sql(db, """
                CREATE OR REPLACE FUNCTION public.laplace_restore_function_bindings()
                    RETURNS void LANGUAGE c AS :'module', 'laplace_restore_function_bindings';
                SELECT public.laplace_restore_function_bindings();
            """)
        active = sql(db, "SELECT probin FROM pg_proc WHERE oid='laplace_standings_scoped(blake3[],blake3[])'::regprocedure;")
        if candidate and active != candidate.with_suffix("").as_posix():
            raise RuntimeError("Scoped reader did not bind to the candidate")
        print("Scoped reader", active, flush=True)
        actual = sql(db, fixture).splitlines()
        if actual != expected:
            raise AssertionError(f"Attestation regression output differs: {actual[:8]!r}")
        print(*actual, sep="\n")
    finally:
        sql("postgres", f'DROP DATABASE "{db}";')


if __name__ == "__main__":
    main()
