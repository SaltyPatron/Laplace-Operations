"""Run candidate deployment checks without updating a checkout, service or database."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from installed_parity import desktop, differences, measure, read_json, linux

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS / "installation"))
from linux_job import execute, package

PRODUCT = Path(os.environ.get("LAPLACE_MONOREPO") or Path(os.environ.get("LAPLACE_SRC") or OPS.parent) / "Laplace")
TESTS = ["tests/runtime-owner.py", "tests/host-repair.py", "tests/database-compatibility.py",
         "tests/substrate-maintain.py", "tests/serving-route.py", "tests/cloud-idle.py",
         "tests/deployment-artifacts.sh", "tests/prepared-artifacts-incremental.sh", "tests/ingest-wal.sh"]
PRODUCT_TEST = "scripts/test-runtime-installation.py"
RUNTIME = "deploy/linux/runtime/"


def sources():
    # Only package named code, tests and public installation declarations.
    # No git metadata, local credentials, installed client files or build outputs.
    operations = [*TESTS, "tests/runtime_checkout.py", "installation/linux_job.py",
                  "operation-events.sh", "operation-lock.sh", "deploy.sh", "ingest.sh", "cloud/idle-stop.py",
                  "installation/modular.py", "installation/modular_steps.py", "installation/database.py",
                  "setup.sh", "machine-env.py", "development/configure-windows.ps1", "installation/runtime.py",
                  "installation/repair.py", "installation/hart-server.json", "installation/hart-server-modular.json",
                  "acceptance/runtime_check.py", "acceptance/installed_parity.py", "acceptance/serving_route.py"]
    product = ["scripts/machine-env.py", PRODUCT_TEST] + [RUNTIME + name for name in (
        "database-sync.py", "application-runtime.py", "database-role.py", "runtime_tls.py", "install.py",
        "hart-server-runtime.json")]
    for folder, root, files in (("Laplace-Operations", OPS, operations), ("Laplace", PRODUCT, product),
                                ("Salty-Suite", OPS.parent / "Salty-Suite", ["machine-env/machine_env.py"])):
        yield from package(folder, root, files)


def suite():
    failed = []
    env = dict(os.environ, LAPLACE_MONOREPO=str(PRODUCT), PYTHONDONTWRITEBYTECODE="1")
    for test in [*(OPS / name for name in TESTS), PRODUCT / PRODUCT_TEST]:
        command = ["bash", str(test)] if test.suffix == ".sh" else [sys.executable, "-B", str(test)]
        result = subprocess.run(command, env=env, cwd=test.parents[1],
                                text=True, capture_output=True, timeout=90)
        print(test.name, result.returncode, result.stdout, result.stderr, file=sys.stderr)
        if result.returncode:
            failed.append(test.name)
    return failed


def installed():
    from installed_parity import run, sha256
    if os.geteuid() == 0:
        raise ValueError("Run the staging checks as an unprivileged operator")
    config = linux("hart-server")
    runtime = PRODUCT / RUNTIME
    env = dict(os.environ, LAPLACE_MONOREPO=str(PRODUCT), PYTHONDONTWRITEBYTECODE="1")
    def invoke(*args):
        return run(["bash", str(OPS / "setup.sh"), *args], env)
    manifest = runtime / "hart-server-runtime.json"
    selected = invoke("runtime", "--select", "--manifest", str(manifest))
    repair = json.loads(invoke("repair", "--check"))
    source = runtime / "database-sync.py"
    client = run([sys.executable, "-B", str(OPS / "installation/runtime.py"), "--print-database-sync"], env)
    if Path(selected) != manifest or Path(repair["database_sync"]) != source or Path(client) != source:
        raise ValueError("Setup, repair and database refresh selected different runtime sources")
    evidence = measure(config)
    spec = importlib.util.spec_from_file_location("candidate_sync", source)
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    actual = evidence["results"]["tier0"]
    sync.validate_substrate_receipt(config["prefix"], actual)
    other = f"{int(actual, 16) ^ 1:064x}"
    try:
        sync.validate_substrate_receipt(config["prefix"], other)
    except ValueError as error:
        if "incompatible" not in str(error):
            raise
    else:
        raise ValueError("Runtime accepted a mismatched substrate")
    evidence["candidate_sync_sha256"] = sha256(source)
    evidence["installed_sync"] = {}
    for location in ("/usr/local/libexec/laplace-database-sync.py", "/usr/local/libexec/laplace-mono/database-sync.py"):
        path = Path(location)
        if path.is_file():
            evidence["installed_sync"][location] = dict(sha256=sha256(path), matches=path.read_text() == source.read_text())
    return evidence


def compare(cloud=False):
    local = None
    try:
        local = measure(desktop())
        print(json.dumps(local, sort_keys=True), flush=True)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Desktop check failed: {error}", file=sys.stderr)
    failed = local is None
    jobs = [(read_json(OPS / "installation/hart-server.json")["host"], sources(), "--installed")]
    if cloud:
        host = read_json(OPS / "cloud/installation.json")["LAPLACE_CLOUD_INSTANCE"]
        closure = package("Laplace-Operations", OPS, ["acceptance/installed_parity.py", "acceptance/runtime_check.py",
                          "installation/linux_job.py", "installation/hart-cloud.json"])
        jobs.append((host, closure, "--installed-cloud"))
    for host, files, mode in jobs:
        try:
            result = execute(host, files, ["python3", "-B", "acceptance/runtime_check.py", mode])
            remote = json.loads(result.stdout)
            if remote["host"] != host:
                raise ValueError("Mismatched host receipt")
            print(json.dumps(remote, sort_keys=True), flush=True)
            mismatch = list(differences(local["results"], remote["results"])) if local else None
            print(json.dumps({"host": host, "different_outputs": mismatch, "candidate_exit": result.returncode}))
            failed |= bool(mismatch or result.returncode)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"{host} check failed: {error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--suite", action="store_true", help="Linux deployment tests on the candidate checkouts")
    modes.add_argument("--staging-suite", action="store_true", help="Run only the candidate deployment contracts on staging")
    modes.add_argument("--installed", action="store_true", help="Include staging preflight and live reads")
    modes.add_argument("--compare", action="store_true", help="Compare installed desktop and staging outputs")
    modes.add_argument("--compare-cloud", action="store_true", help="Include the running cloud database")
    modes.add_argument("--installed-cloud", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.staging_suite:
        host = read_json(OPS / "installation/hart-server.json")["host"]
        sys.exit(execute(host, sources(), ["python3", "-B", "acceptance/runtime_check.py", "--suite"],
                         capture=False).returncode)
    if args.compare or args.compare_cloud:
        sys.exit(compare(args.compare_cloud))
    if args.installed_cloud:
        print(json.dumps(measure(linux("hart-cloud"))))
        sys.exit(0)
    failures = suite()
    if args.installed:
        print(json.dumps(installed()))
    sys.exit(int(bool(failures)))
