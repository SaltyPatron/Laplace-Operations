"""Hash sorted stored testimony on the database host. Only summaries cross SSH."""
import argparse
import hashlib
import json
import re
import socket
import subprocess
import sys
from pathlib import Path


def digest(args):
    if socket.gethostname().split(".")[0] != args.host:
        raise ValueError("Unexpected database host")
    witnesses = sorted(set(args.witness))
    if not all(re.fullmatch("[a-f0-9]{32}", item) for item in witnesses):
        raise ValueError("Expected hexadecimal witness IDs")
    ids = ",".join(f"'{item}'" for item in witnesses)
    # A single statement snapshot. Include explicit lineage overrides and exact
    # IEEE-754 score/trust bits. Retain multiplicity and separate registry rows.
    query = f"""COPY (
        SELECT witness,claim,lineage,games,tokens,encode(float8send(score),'hex'),
               "position",encode(float8send(trust),'hex')
        FROM public.attestation WHERE witness IN ({ids})
        ORDER BY witness,claim,lineage NULLS FIRST
    ) TO STDOUT"""
    result = {w: dict(claims=hashlib.sha256(), testimony=hashlib.sha256(),
                      registrations=0, rows=0, distinct_claims=0) for w in witnesses}
    previous = None
    command = ["psql", "-XwAtq", "-h", "/tmp", "-U", "laplace", "-d", "laplace",
               "-v", "ON_ERROR_STOP=1", "-c", query]
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        for line in process.stdout:
            witness, claim, payload = line.split(b"\t", 2)
            row = result[witness.decode("ascii")]
            if claim == witness:
                row["registrations"] += 1
                row["registration_sha256"] = hashlib.sha256(line).hexdigest()
                continue
            row["rows"] += 1
            row["testimony"].update(line)
            key = (witness, claim)
            if key != previous:
                row["claims"].update(claim + b"\n")
                row["distinct_claims"] += 1
                previous = key
        if process.wait():
            raise SystemExit("Database read failed")
    for row in result.values():
        for key in ("claims", "testimony"):
            row[key + "_sha256"] = row.pop(key).hexdigest()
    print(json.dumps(dict(host=args.host, witnesses=result), indent=2))
    if any(row["registrations"] != 1 or not row["rows"] for row in result.values()):
        raise SystemExit("Missing registration or testimony")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["hart-server", "hart-cloud"])
    parser.add_argument("witness", nargs="+")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if args.worker:
        digest(args)
    else:
        ops = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(ops / "installation"))
        from linux_job import execute, package
        script = "acceptance/witness_digest.py"
        command = ["python3", "-B", script, "--worker", args.host, *args.witness]
        sys.exit(execute(args.host, package("Laplace-Operations", ops, [script]),
                         command, capture=False, timeout=None).returncode)
