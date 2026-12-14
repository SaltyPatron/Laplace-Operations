"""Install public verifier grants from an authenticated OpenBao administrator session."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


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


def policy(site, change=None):
    host, target = SITES[site]
    command = ["python3", "-B", "-c", INSTALL, host, target]
    if site == "production":
        command = ["sudo", "-n", *command]
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, shlex.join(command)],
        input=json.dumps(change), text=True, stdout=subprocess.PIPE, timeout=30)
    if result.returncode:
        raise SystemExit(f"Policy installation failed on {host}")
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", choices=SITES)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--expires", type=dt.datetime.fromisoformat)
    action.add_argument("--revoke")
    parser.add_argument("--reactivate", action="store_true")
    args = parser.parse_args()
    if args.reactivate and not args.expires:
        parser.error("Reactivation requires a new grant expiry")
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
