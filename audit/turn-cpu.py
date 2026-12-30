"""Linux process, backend and I/O sampling for a read-only native turn.
Run beside profile-turn.py on the database host. Example:
python3 turn-cpu.py /path/to/laplace "prompt" > measurement.json
PostgreSQL and disk deltas can include concurrent activity. Process CPU ticks
are sampled lower bounds. No logging configuration or statistics are changed.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import threading
import time

if "analyze" not in globals():
    analyze = runpy.run_path(str(Path(__file__).with_name("profile-turn.py")))["analyze"]

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("engine")
ap.add_argument("prompt")
ap.add_argument("--statement-ms", type=int, default=20000)
args = ap.parse_args()
if args.statement_ms <= 0:
    ap.error("--statement-ms must be positive")
engine = str(Path(args.engine).resolve(strict=True))
target = json.loads(subprocess.check_output([engine, "--where"]))
if not target["database_host"].startswith("/"):
    ap.error("CPU sampling requires a local PostgreSQL Unix socket")
tag = "lp_audit_" + str(os.getpid())
env = dict(os.environ, PGAPPNAME=tag, LAPLACE_TIMES="1",
           PGOPTIONS=f"-c default_transaction_read_only=on -c statement_timeout={args.statement_ms} -c client_min_messages=debug1")
psql = subprocess.Popen(["psql", "-XqAtw", "-v", "ON_ERROR_STOP=1", "-h", target["database_host"],
                         "-U", target["database_role"], "-d", target["database"]],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                        env=dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=3000"))


def sql(command):
    psql.stdin.write(command + ";\n")
    psql.stdin.flush()
    return json.loads(psql.stdout.readline())


def snapshot():
    return sql("""select coalesce(json_object_agg(queryid,x),'{}') from (
      select queryid,substring(query,'(?i)(laplace_[a-z_0-9]+)\\s*\\(') op,stats_since,calls,rows,
      total_exec_time,shared_blks_read,shared_blks_hit,shared_blk_read_time,temp_blks_read,
      parallel_workers_to_launch,parallel_workers_launched from pg_stat_statements
      where dbid=(select oid from pg_database where datname=current_database()) and toplevel
      and userid=current_user::regrole and query ~* 'laplace_[a-z_0-9]+\\s*\\('
      and query not ilike '%pg_stat_statements%') x""")


def machine():
    return {"cpu": {r[0]: list(map(int, r[1:9])) for r in map(str.split, Path("/proc/stat").read_text().splitlines())
                    if re.fullmatch("cpu[0-9]+", r[0])},
            "disk": {r[2]: list(map(int, r[3:14])) for r in map(str.split, Path("/proc/diskstats").read_text().splitlines())
                     if Path("/sys/block", r[2]).exists() and not r[2].startswith("loop")}}


def process(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return [int(fields[11])+int(fields[12]), int(fields[17]), int(fields[36]), fields[0]]
    except (ProcessLookupError, FileNotFoundError):
        return None


def collect(stream, output, trace=False):
    for line in stream:
        output.append(line)
        if trace:
            m = re.match(r"\[TIME\] (?:begin |probe=\d+ |failed ).*?backend=(\d+)", line)
            if m:
                markers.append((time.monotonic()-start, line.strip()))
                pids.add(int(m[1]))


old = snapshot()
pending = sql("""select coalesce(sum(pending_pages),0) from laplace_pending_gin_indexes(
    array(select inhrelid from pg_inherits where inhparent='physicality'::regclass),0)""")
first = machine()
started_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
start = time.monotonic()
cmd = [engine, "turn", "--read", "--times", "--receipt-stdout", "--seed", "1", "--", args.prompt]
child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
pids = set()
out, err, samples, markers = [], [], [], []
threads = [threading.Thread(target=collect, args=(child.stdout, out)),
           threading.Thread(target=collect, args=(child.stderr, err, True))]
for thread in threads:
    thread.start()
try:
    while child.poll() is None:
        ids = ",".join(map(str, sorted(pids))) or "-1"
        active = sql(f"""select coalesce(json_agg(json_build_array(pid,leader_pid,state,wait_event_type,wait_event,
              substring(query,'(?i)(laplace_[a-z_0-9]+)\\s*\\('))),'[]') from pg_stat_activity
              where (application_name='{tag}' or pid in ({ids}) or leader_pid in ({ids}))
              and datname=current_database()""")
        observed = pids | {a[0] for a in active} | {child.pid}
        elapsed = time.monotonic()-start
        samples.append([elapsed, {pid: process(pid) for pid in observed}, active])
        if elapsed > 90:
            raise TimeoutError("90s limit on audit child")
        time.sleep(0.05)
finally:
    if child.poll() is None:
        child.terminate()
    child.wait()
    for thread in threads:
        thread.join()
elapsed = time.monotonic()-start
last = machine()
new = snapshot()
psql.stdin.close()
psql.wait()
trace = analyze("".join(out), "".join(err))
if child.returncode:
    trace["incomplete"].append(f"Engine exited {child.returncode}")
changes = []
for key, row in new.items():
    prev = old.get(key, {})
    if prev and row["stats_since"] != prev["stats_since"]:
        raise RuntimeError("Statement counter was replaced")
    delta = {k: v-prev.get(k, 0) for k, v in row.items() if k not in ("op", "queryid", "stats_since")}
    if delta["calls"]:
        changes.append(dict(delta, queryid=key, op=row["op"]))
trace.update(machine=os.uname().nodename, engine=engine, db=target["database"], cmd=cmd,
             started_at=started_at, markers=markers, exit_code=child.returncode,
             statement_ms=args.statement_ms, errors=err[-5:] if child.returncode else [],
             omp={k: env.get(k) for k in ("KMP_BLOCKTIME", "OMP_WAIT_POLICY", "OMP_NUM_THREADS")},
             hz=os.sysconf("SC_CLK_TCK"), cli=child.pid, backend_ids=sorted(pids), samples=samples,
             process_seconds=elapsed, before=first, after=last, pending_pages=pending,
             statements=sorted(changes,key=lambda r: -r["total_exec_time"]),
             timing=[x.strip() for x in err if x.startswith("[TIME]") and "backend=" not in x],
             windows=[json.loads(x) for x in out if x.startswith(('{"event":"resolve"', '{"event":"packed_spans"'))])
print(json.dumps(trace))
if child.returncode or trace["incomplete"]:
    raise SystemExit(1)
