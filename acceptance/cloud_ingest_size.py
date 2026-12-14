"""Observe database size at each completed source during a cloud ingest, without scanning the substrate."""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS / "cloud"))
from readback import progress


def observe(pid, config):
    if socket.gethostname().split(".")[0] != config["host"]:
        raise ValueError("Unexpected observation host")
    parent = Path(f"/proc/{pid}")
    if (parent / "comm").read_text().strip() != "laplace":
        raise ValueError("Expected the installed ingest supervisor")
    machine = config["machine"]
    psql = Path(machine["LAPLACE_PG_DIR"]) / "bin/psql"
    seen = set()
    children = set()
    while True:
        try:
            children.update(map(int, (parent / f"task/{pid}/children").read_text().split()))
        except FileNotFoundError:
            pass
        for row in reversed(progress(Path("/repos/work"))):
            if row.get("pid") not in children or row.get("event") not in ("complete", "failed"):
                continue
            if row["run_id"] in seen:
                continue
            observed = subprocess.check_output([psql, "-XwAtq", "-h", config["socket"],
                "-U", machine["LAPLACE_ROLE"], "-p", machine["LAPLACE_PGPORT"], "-d", config["database"],
                "-c", "SELECT json_build_object('observed_at',clock_timestamp(),'database_oid',oid,"
                "'database_bytes',pg_database_size(oid)) FROM pg_database WHERE datname=current_database()"],
                text=True, timeout=30)
            print(json.dumps(dict(row, **json.loads(observed))), flush=True)
            seen.add(row["run_id"])
        if not parent.exists():
            return
        time.sleep(0.25)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int, help="PID of the cloud laplace ingest supervisor")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    config = json.loads((OPS / "installation/hart-cloud.json").read_text())
    if args.worker:
        observe(args.pid, config)
    else:
        sys.path.insert(0, str(OPS / "installation"))
        from linux_job import execute, package
        files = ["acceptance/cloud_ingest_size.py", "cloud/readback.py", "installation/hart-cloud.json"]
        result = execute(config["host"], package("Laplace-Operations", OPS, files),
                         ["python3", "-B", files[0], str(args.pid), "--worker"], capture=False, timeout=None)
        sys.exit(result.returncode)
