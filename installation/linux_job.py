"""Execute allowlisted checkout files as an unprivileged SSH job with temporary storage."""
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

# File payload goes to stdin, never through command interpolation.
RECEIVER = """
import base64,json,os,socket,subprocess,sys,tempfile
from pathlib import Path
job=json.load(sys.stdin)
if os.geteuid()==0 or socket.gethostname().split('.')[0].lower()!=job['host']:
    raise SystemExit('Unexpected execution host or privileged SSH login')
with tempfile.TemporaryDirectory(prefix='laplace-candidate-') as tmp:
    root=Path(tmp)
    for name, data in job['files'].items():
        path=root/name
        if not path.resolve().is_relative_to(root):
            raise ValueError('Invalid package path')
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(base64.b64decode(data,validate=True))
    env=dict(os.environ,TMPDIR=tmp,PYTHONDONTWRITEBYTECODE='1')
    if (root/'Laplace').is_dir():
        env['LAPLACE_MONOREPO']=str(root/'Laplace')
    sys.exit(subprocess.call(job['argv'],cwd=root/'Laplace-Operations',env=env))
"""


def package(folder, root, files):
    for name in files:
        path = root / name
        if not path.resolve(strict=True).is_relative_to(root.resolve()):
            raise ValueError(f"Source outside checkout: {path}")
        data = path.read_bytes()
        if path.suffix in (".sh", ".py", ".env") or name == "laplace-ops":
            data = data.replace(b"\r\n", b"\n")
        yield folder + "/" + name, data


def execute(host, sources, argv, *, timeout=360, capture=True):
    if not re.fullmatch("[a-z][a-z0-9.-]+", host):
        raise ValueError("Invalid SSH target")
    files = {name: base64.b64encode(data).decode("ascii") for name, data in sources}
    data = json.dumps(dict(files=files, host=host, argv=argv), sort_keys=True).encode()
    print("Job SHA-256", hashlib.sha256(data).hexdigest(), file=sys.stderr, flush=True)
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
                           "python3 -B -c " + shlex.quote(RECEIVER)], input=data,
                          stdout=subprocess.PIPE if capture else None, timeout=timeout)


if __name__ == "__main__":
    ops = Path(__file__).resolve().parents[1]
    declaration = json.loads((ops / "cloud/installation.json").read_text())
    host = declaration["LAPLACE_CLOUD_INSTANCE"]
    action, = sys.argv[1:]
    if action not in ("plan", "ingest", "inspect"):
        raise SystemExit("Expected plan, ingest or inspect")
    files = ["cloud/readback.py"]
    argv = ["python3", "-B", "cloud/readback.py", host]
    if action != "inspect":
        files = ["operation-lock.sh", "operation-events.sh", "machine-env.py", "laplace.env", "ingest.sh"]
        argv = ["bash", "ingest.sh", "--installed"]
        if action == "plan":
            argv.append("--plan")
    sources = package("Laplace-Operations", ops, files)
    sys.exit(execute(host, sources, argv, capture=False, timeout=None).returncode)
