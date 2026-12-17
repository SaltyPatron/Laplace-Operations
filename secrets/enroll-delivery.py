"""Install public verifier grants and bind an existing delivery grant to GitHub Actions."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import uuid


SITES = {
    "staging": ("hart-server", "/repos/installation/laplace/workloads.json"),
    "production": ("hart-prod", "/etc/laplace/workloads.json"),
}

# Only public identifiers and grants cross SSH. The installation administrator
# owns the policy directory, independently of the runner and API accounts.
INSTALL = """
import json, os, pathlib, socket, sys, tempfile
host, target = sys.argv[1:]
if socket.gethostname().split('.')[0] != host:
    raise SystemExit('Unexpected installation host')
path = pathlib.Path(target)
for parent in reversed(path.parents):
    parent.mkdir(mode=0o755, exist_ok=True)
    st = parent.lstat()
    if parent.is_symlink() or st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
        raise SystemExit(f'Unprotected installation directory: {parent}')
if path.is_symlink() or (path.exists() and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022)):
    raise SystemExit('Unprotected verifier policy')
previous = path.read_text() if path.exists() else ''
change = json.load(sys.stdin)
if change:
    if previous != change['before']:
        raise SystemExit('Policy changed during enrollment')
    if previous != change['after']:
        fd, name = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(change['after'])
            os.chmod(name, 0o644)
            os.replace(name, path)
        finally:
            pathlib.Path(name).unlink(missing_ok=True)
    previous = path.read_text()
print(json.dumps(previous))
"""


def policy(site, change=None, *, github=False):
    host, target = SITES[site]
    if github:
        target = target.removesuffix(".json") + ".github.json"
    command = ["python3", "-B", "-c", INSTALL, host, target]
    if site == "production":
        command = ["sudo", "-n", *command]
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, shlex.join(command)],
        input=json.dumps(change), text=True, stdout=subprocess.PIPE, timeout=30)
    if result.returncode:
        raise SystemExit(f"Policy installation failed on {host}")
    return json.loads(result.stdout)


def bind_github(site):
    # The binding has no authority of its own. Both verifiers also read the
    # original grant on every use, so withdrawal and expiry stay effective.
    source = json.loads(policy(site))
    if (source["environment"] != site or source["role"] != f"laplace-{site}-verify" or
            source["audience"] != f"urn:laplace:{site}:verification"):
        raise ValueError("Unexpected delivery policy")
    grants = [g for g in source["grants"] if g["owner"] == "Laplace-Operations"
              and g["workspace"] == "deployment-verification" and g["purpose"] == "deployment verification"
              and g["scopes"] == ["runtime.read"]]
    if len(grants) != 1 or grants[0]["enabled"] is not True or (
            dt.datetime.fromisoformat(grants[0]["expiresAt"]) <= dt.datetime.now(dt.timezone.utc)):
        raise ValueError("One active delivery principal is required")
    binding = dict(environment=site, principalId=str(uuid.UUID(grants[0]["principalId"])),
                   repository="SaltyPatron/Laplace", repositoryId="1246058537", repositoryOwnerId="259472962")
    before = policy(site, github=True)
    if before and json.loads(before) != binding:
        raise ValueError("A different GitHub delivery binding already exists")
    expected = json.dumps(binding, indent=2) + "\n"
    if policy(site, dict(before=before, after=expected), github=True) != expected:
        raise RuntimeError("Installed GitHub binding differs")
    print(site, "GitHub delivery binding read back", "unchanged" if before == expected else "installed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=SITES)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--expires", type=dt.datetime.fromisoformat)
    action.add_argument("--revoke")
    action.add_argument("--bind-github", action="store_true",
                        help="Bind a previously enrolled delivery principal to its GitHub Actions jobs")
    parser.add_argument("--reactivate", action="store_true")
    args = parser.parse_args()
    if args.reactivate and not args.expires:
        parser.error("Reactivation requires a new grant expiry")
    if args.bind_github:
        bind_github(args.site)
        return
    if os.environ.get("BAO_ADDR", "").rstrip("/") != "https://openbao.hartonomous.com":
        parser.error("Select the installation's OpenBao administrator session")
    previous = policy(args.site)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "workloads.json"
        if previous:
            path.write_text(previous, encoding="utf-8")
        command = [sys.executable, str(Path(__file__).with_name("workload-identity.py")), "--policy", str(path)]
        if args.revoke:
            command += ["--revoke", args.revoke]
        else:
            command += ["--github-delivery", "--environment", args.site, "--owner", "Laplace-Operations",
                        "--workspace", "deployment-verification", "--scope", "runtime.read",
                        "--expires", args.expires.isoformat()]
            if args.reactivate:
                command.append("--reactivate")
        subprocess.run(command, check=True)
        expected = path.read_text(encoding="utf-8")
        if policy(args.site, dict(before=previous, after=expected)) != expected:
            raise RuntimeError("Installed verifier grant differs")
        print(args.site, "policy read back", "unchanged" if previous == expected else "updated")


if __name__ == "__main__":
    main()
