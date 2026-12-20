"""Measure real read-only turns and per-statement deltas on the installed desktop database.

Run from the configured development shell, e.g. python audit/turn-statements.py --case 10 --case 11.
The counters cover the whole role and database during each interval, including concurrent
activity. They do not include nested statements. No statistics are reset. The exit status
reflects the grounding checks. Timings are measurements, without a pass/fail cutoff.
"""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
from corpus_effect import database_signature, probe, verified_target
from grounding import CASES, check, read_claims, sha256, verify_steps


SNAPSHOT = r"""
SELECT json_build_object('reset', stats_reset, 'dealloc', dealloc, 'ts', clock_timestamp(),
  'statements', (SELECT coalesce(json_object_agg(queryid, json_build_object(
    'since', stats_since, 'calls', calls, 'rows', rows, 'ms', total_exec_time,
    'plans', plans, 'planning_ms', total_plan_time, 'workers_planned', parallel_workers_to_launch,
    'workers_launched', parallel_workers_launched,
    'hits', shared_blks_hit, 'reads', shared_blks_read, 'read_ms', shared_blk_read_time,
    'dirtied', shared_blks_dirtied, 'writes', shared_blks_written, 'temp_reads', temp_blks_read,
    'temp_written', temp_blks_written,
    'functions', ARRAY(SELECT DISTINCT m[1] FROM regexp_matches(query,
      '(laplace_[a-z_0-9]+)\s*\(', 'gi') m ORDER BY 1)
    )), '{}')
    FROM pg_stat_statements WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND userid=current_user::regrole AND toplevel AND calls>0 AND query NOT ILIKE '%pg_stat_statements%'))
FROM pg_stat_statements_info
"""


def changes(before, after):
    old = before["statements"]
    current = after["statements"]
    if (before["reset"] != after["reset"] or before["dealloc"] != after["dealloc"]
            or old.keys() - current.keys()):
        raise ValueError("Statement counters were reset or evicted during the measurement")
    rows = []
    for key, data in current.items():
        previous = old.get(key, {})
        if previous and previous["since"] != data["since"]:
            raise ValueError(f"Statement {key} was replaced during the measurement")
        diff = {k: v - previous.get(k, 0) for k, v in data.items() if k not in ("since", "functions")}
        if any(v < 0 for v in diff.values()):
            raise ValueError(f"Decreased counters for statement {key}")
        if diff["calls"]:
            rows.append(dict(queryid=key, functions=data["functions"], **diff))
    return sorted(rows, key=lambda r: (-r["ms"], r["queryid"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, choices=range(1, len(CASES)+1), action="append", required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--candidate", type=Path)
    source.add_argument("--product", type=Path, help="IIS web root containing active.json")
    args = parser.parse_args()
    args.host = None
    args.reader = "product" if args.product else None
    args.release_root = args.product
    config, engine, share, env, conn, query, server = verified_target(args)
    print(json.dumps(dict(host=config["host"], server=server, engine=sha256(engine),
                          firmware=sha256(Path(env["LAPLACE_FIRMWARE"])),
                          revisions=config.get("revisions"), scope="database and role")), flush=True)
    success = True
    for index in args.case:
        prompt, expected = CASES[index-1]
        before = query(SNAPSHOT)
        start = time.perf_counter_ns()
        case, = probe(engine, env, conn, [(prompt, None, None)], None)
        elapsed_ms = (time.perf_counter_ns() - start) / 1e6
        after = query(SNAPSHOT)
        delta = changes(before, after)
        if not delta and case["work"]["db_probes"]:
            raise ValueError("No visible SQL counters for a turn reporting database activity")
        passed = check(case, expected)
        if expected:
            passed &= verify_steps(case, read_claims(query, [case], None))
        print(json.dumps(dict(index=index, prompt=prompt, text=case["text"], disposition=case["disposition"],
                              work=case["work"], elapsed_ms=elapsed_ms, grounded_check=passed,
                              start=before["ts"], end=after["ts"],
                              statements=delta)), flush=True)
        success &= passed
    if database_signature(query) != server:
        raise ValueError("Server changed during measurement")
    return int(not success)


if __name__ == "__main__":
    sys.exit(main())
