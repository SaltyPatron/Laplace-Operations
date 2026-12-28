"""Measure real read-only turns and per-statement deltas on the installed desktop database.

Run from the configured development shell, e.g. python audit/turn-statements.py --case 10 --case 11.
The counters cover the whole role and database during each interval, including concurrent
activity. Nested SQL (including SPI) is reported separately when tracking is set to all.
Parent timings already include nested work. Use --functions for backend C and SQL
function calls that have no separate statement ID. Function counters span the
database, including other roles with tracking enabled. Inlined functions do not
produce function calls. Pending GIN pages are sampled outside the counter interval.
The reader's session setting cannot establish another connection's writer setting.
No statistics are reset. The exit status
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
  'track', current_setting('pg_stat_statements.track'),
  'db_reset', (SELECT stats_reset FROM pg_stat_database WHERE datname=current_database()),
  'function_tracking', current_setting('track_functions'),
  'routines', (SELECT coalesce(json_object_agg(funcid, json_build_object(
      'signature', funcid::regprocedure::text, 'calls', calls, 'total_ms', total_time, 'self_ms', self_time
    )), '{}') FROM pg_stat_user_functions
    WHERE current_setting('track_functions')='all' AND starts_with(funcname, 'laplace_') AND calls>0),
  'statements', (SELECT coalesce(json_object_agg(queryid::text || ':' || toplevel::text, json_build_object(
    'since', stats_since, 'calls', calls, 'rows', rows, 'ms', total_exec_time,
    'plans', plans, 'planning_ms', total_plan_time, 'workers_planned', parallel_workers_to_launch,
    'workers_launched', parallel_workers_launched,
    'hits', shared_blks_hit, 'reads', shared_blks_read, 'read_ms', shared_blk_read_time,
    'dirtied', shared_blks_dirtied, 'writes', shared_blks_written, 'temp_reads', temp_blks_read,
    'temp_written', temp_blks_written,
    'functions', ARRAY(SELECT DISTINCT m[1] FROM regexp_matches(query,
      '(laplace_[a-z_0-9]+)\s*\(', 'gi') m ORDER BY 1)
    )), '{}')
    FROM @schema@.pg_stat_statements WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND userid=current_user::regrole AND calls>0 AND query NOT ILIKE '%pg_stat_statements%'))
FROM @schema@.pg_stat_statements_info
"""

GIN_STATE = """
SELECT json_build_object('ts', clock_timestamp(), 'block_bytes', current_setting('block_size')::int,
  'reader_limit_bytes', pg_size_bytes(current_setting('gin_pending_list_limit')),
  'indexes', json_object_agg(i.relname, json_build_object(
    'pending_pages', g.pending_pages,
    'override_bytes', (SELECT option_value::bigint*1024 FROM pg_options_to_table(i.reloptions)
                       WHERE option_name='gin_pending_list_limit'))))
FROM laplace_pending_gin_indexes(
    ARRAY(SELECT inhrelid FROM pg_inherits WHERE inhparent='physicality'::regclass), 0) g
JOIN pg_class i ON i.oid=g.indexrelid
"""


def gin_state(query):
    state = query(GIN_STATE)
    if not state["indexes"]:
        raise ValueError("No physicality GIN indexes visible to the reader")
    state["pending_pages"] = sum(i["pending_pages"] for i in state["indexes"].values())
    return state


def snapshot_sql(query):
    # The extension can be installed outside the client's search_path.
    schema = query("SELECT to_json((SELECT quote_ident(n.nspname) FROM pg_extension e "
                   "JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='pg_stat_statements'))")
    if not schema:
        raise ValueError("pg_stat_statements is not installed in the selected database")
    return SNAPSHOT.replace("@schema@", schema)


def changes(before, after):
    if before["track"] != after["track"] or before["track"] == "none":
        raise ValueError("Statement tracking changed or was disabled during the measurement")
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
            queryid, level = key.split(":")
            rows.append(dict(queryid=queryid, toplevel=level == "true", functions=data["functions"], **diff))
    return sorted(rows, key=lambda r: (not r["toplevel"], -r["ms"], r["queryid"]))


def function_changes(before, after):
    if before["function_tracking"] != "all" or after["function_tracking"] != "all":
        raise ValueError("The requested session function tracking is not active")
    old, current = before["routines"], after["routines"]
    if before["db_reset"] != after["db_reset"] or old.keys() - current.keys():
        raise ValueError("Function statistics changed or were reset during the measurement")
    rows = []
    for oid, routine in current.items():
        previous = old.get(oid, {})
        diff = {k: routine[k] - previous.get(k, 0) for k in ("calls", "total_ms", "self_ms")}
        if any(v < 0 for v in diff.values()) or previous.get("signature", routine["signature"]) != routine["signature"]:
            raise ValueError(f"Function {oid} changed or its statistics were reset")
        if diff["calls"]:
            rows.append(dict(oid=oid, signature=routine["signature"], **diff))
    return sorted(rows, key=lambda r: (-r["self_ms"], r["signature"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, choices=range(1, len(CASES)+1), action="append", required=True)
    parser.add_argument("--functions", action="store_true",
                        help="Set track_functions=all for these connections only (requires SET privilege)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--candidate", type=Path)
    source.add_argument("--product", type=Path, help="IIS web root containing active.json")
    args = parser.parse_args()
    args.host = None
    args.reader = "product" if args.product else None
    args.release_root = args.product
    config, engine, share, env, conn, query, server = verified_target(args)
    if args.functions:
        env["PGOPTIONS"] += " -c track_functions=all"
    snapshot = snapshot_sql(query)
    print(json.dumps(dict(host=config["host"], server=server, engine=sha256(engine),
                          firmware=sha256(Path(env["LAPLACE_FIRMWARE"])),
                          revisions=config.get("revisions"), scope="database and role",
                          function_scope="database, all tracked roles" if args.functions else None)), flush=True)
    success = True
    for index in args.case:
        prompt, expected = CASES[index-1]
        gin_before = gin_state(query)
        before = query(snapshot)
        start = time.perf_counter_ns()
        case, = probe(engine, env, conn, [(prompt, None, None)], None)
        elapsed_ms = (time.perf_counter_ns() - start) / 1e6
        after = query(snapshot)
        gin_after = gin_state(query)
        delta = changes(before, after)
        routines = function_changes(before, after) if args.functions else None
        if args.functions and not routines and case["work"]["db_probes"]:
            raise ValueError("No visible Laplace function counters for a turn reporting database activity")
        if not any(row["toplevel"] for row in delta) and case["work"]["db_probes"]:
            raise ValueError("No visible SQL counters for a turn reporting database activity")
        passed = check(case, expected)
        if expected:
            passed &= verify_steps(case, read_claims(query, [case], None))
        print(json.dumps(dict(index=index, prompt=prompt, text=case["text"], disposition=case["disposition"],
                              work=case["work"], elapsed_ms=elapsed_ms, grounded_check=passed,
                              start=before["ts"], end=after["ts"],
                              gin_before=gin_before, gin_after=gin_after,
                              tracking=after["track"], database_functions=routines,
                              statements=[row for row in delta if row["toplevel"]],
                              nested_statements=[row for row in delta if not row["toplevel"]])), flush=True)
        success &= passed
    if database_signature(query) != server:
        raise ValueError("Server changed during measurement")
    return int(not success)


if __name__ == "__main__":
    sys.exit(main())
