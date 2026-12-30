"""Linux perf for one read-only native CLI process and its threads only.

python3 turn-perf.py /path/to/laplace 'What is a dog?' sample
python3 turn-perf.py /path/to/laplace 'What is a dog?' stat
No perf.data files or backend attachment. Times bounding contract spans use
receipt of stderr lines on the monotonic clock, so attribution is approximate.
"""
import argparse
import collections
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import threading
import time

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("cli")
ap.add_argument("prompt")
ap.add_argument("mode", choices=("sample", "stat"))
args = ap.parse_args()
cli = str(Path(args.cli).resolve(strict=True))
target = json.loads(subprocess.check_output([cli, "--where"]))
command = [cli, "turn", "--read", "--times", "--receipt-stdout", "--seed", "1", "--", args.prompt]
env = dict(os.environ, LC_ALL="C", LAPLACE_TIMES="1", PGAPPNAME="laplace_native_perf",
           PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=20000")
report = dict(host=platform.node(), release=target["release"], database=target["database"],
              timestamp=time.time(), mode=args.mode, command=command,
              omp={k: env.get(k) for k in ("KMP_BLOCKTIME", "OMP_WAIT_POLICY", "OMP_NUM_THREADS")})
if args.mode == "stat":
    counters = ("task-clock,context-switches,cpu-migrations,page-faults,cycles:u,"
                "instructions:u,branches:u,branch-misses:u,cache-references:u,cache-misses:u")
    prefix = ["perf", "stat", "--no-big-num", "-x", ";", "-e", counters, "--"]
else:
    prefix = ["perf", "record", "-q", "--no-buildid-cache", "--clockid", "mono",
              "-F", "499", "-e", "cycles:u", "-o", "-", "--"]
report["perf"] = prefix
start = time.monotonic()
proc = subprocess.Popen(prefix+command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
lines = []


def trace():
    for line in proc.stderr:
        lines.append((time.monotonic(), line.decode(errors="replace").strip()))


worker = threading.Thread(target=trace)
worker.start()
if args.mode == "sample":
    decoded = subprocess.run(["perf", "script", "-i", "-", "--ns", "-F",
                              "time,pid,tid,ip,sym,symoff,dso"], stdin=proc.stdout,
                             capture_output=True, text=True, timeout=90, check=True)
    proc.stdout.close()
    report["decoder_messages"] = decoded.stderr.splitlines()
else:
    for line in proc.stdout:
        lines.append((time.monotonic(), line.decode(errors="replace").strip()))
status = proc.wait()
worker.join()
if status:
    raise RuntimeError((status, lines[-6:]))
report["elapsed"] = time.monotonic()-start
spans, opens, stats = [], {}, []
for stamp, line in sorted(lines):
    if line.startswith('{"event":'):
        e = json.loads(line)
        if e["event"] == "work":
            report["work"] = e
        elif e["event"] == "realize":
            report["decision"] = e["decision_id"]
            report["firmware"] = e["firmware_id"]
    elif line.startswith("[TIME] begin "):
        pid, contract = re.search(r"backend=(\d+) contract=(\S+)", line).groups()
        if pid in opens:
            raise ValueError(line)
        opens[pid] = (stamp, contract)
    elif line.startswith("[TIME] probe="):
        c, rows, ms, pid = re.search(r"contract=(\S+) rows=(\d+) elapsed=([\d.]+)ms backend=(\d+)", line).groups()
        a, expected = opens.pop(pid)
        if c != expected:
            raise ValueError(line)
        spans.append(dict(contract=c, pid=int(pid), rows=int(rows), ms=float(ms), begin=a, end=stamp))
    elif args.mode == "stat" and line.count(";") >= 4:
        stats.append(line.split(";"))
if opens or not spans or "work" not in report or "decision" not in report:
    raise ValueError(("incomplete measurement", len(spans), list(report), [x[1][:90] for x in lines[-4:]]))
report["spans"] = spans
if args.mode == "stat":
    if not stats:
        raise ValueError("missing perf stat counters")
    report["stat"] = stats
else:
    samples, bad = [], []
    by_object, by_symbol, by_tid, by_phase = (collections.Counter() for _ in range(4))
    for line in decoded.stdout.splitlines():
        if not line.strip():
            continue
        r = re.match(r"\s*(\d+)\s*/\s*(\d+)\s+([\d.]+):\s+(\S+)\s+(.*?) \((.+)\)$", line)
        if not r:
            bad.append(line)
            continue
        pid, tid, when, ip, symbol, dso = r.groups()
        phase = next((i for i,x in enumerate(spans) if x["begin"] <= float(when) <= x["end"]), -1)
        module = Path(dso).name
        by_object[module] += 1
        by_symbol[module+"!"+symbol.split("+0x")[0]] += 1
        by_tid[tid] += 1
        by_phase[spans[phase]["contract"] if phase >= 0 else "(outside)"] += 1
        samples.append([float(when), int(pid), int(tid), module, symbol, phase])
    if not samples or bad:
        raise ValueError((len(samples), len(bad), bad[:3]))
    report.update(samples=samples, modules=by_object, symbols=by_symbol, threads=by_tid, phases=by_phase)
print(json.dumps(report))
