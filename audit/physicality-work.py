"""Read-only PG18 Laplace work audit. Run on the database host, e.g.
python3 physicality-work.py --host /tmp --user laplace > work.json
Requires psql, the canonical schema, and pg_stat_statements. Uses existing
authentication. Each sample records its IDs so heap order is never implicit.
Host counters include other workloads. Timed plans omit client transfer.
"""
import argparse
import json
import platform
import re
import subprocess
import time
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--host", required=True)
parser.add_argument("--user", required=True)
parser.add_argument("--database", default="laplace")
parser.add_argument("--repeats", type=int, default=5, choices=range(1, 21))
parser.add_argument("--presence", action="store_true",
                    help="Measure sequential local psql calls, using the same tier-3 IDs each pass")
args = parser.parse_args()
psql = subprocess.Popen(["psql", "-XqwAt", "-v", "ON_ERROR_STOP=1", "-h", args.host,
                         "-U", args.user, "-d", args.database],
                        text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
report = {"machine": platform.node(), "runs": []}


def query(sql):
    psql.stdin.write(sql + ";\n\\echo done\n")
    psql.stdin.flush()
    lines = []
    for line in psql.stdout:
        if line.rstrip() == "done":
            return "".join(lines).strip()
        lines.append(line)
    raise RuntimeError("psql stopped before completing " + sql[:150])


def rows(sql):
    return json.loads(query("select coalesce(json_agg(x),'[]') from (" + sql + ") x"))


def host():
    sample = {"t": time.monotonic()}
    if platform.system() == "Linux":
        sample["cpu"] = {r[0]: list(map(int, r[1:9])) for r in
                         map(str.split, Path("/proc/stat").read_text().splitlines())
                         if re.fullmatch(r"cpu\d+", r[0])}
        sample["disk"] = {r[2]: list(map(int, r[3:14])) for r in
                          map(str.split, Path("/proc/diskstats").read_text().splitlines())
                          if Path("/sys/block", r[2]).exists() and not r[2].startswith("loop")}
    return sample


def begin():
    query("begin isolation level repeatable read read only; set local lock_timeout='1s'; "
          "set local statement_timeout='15s'; set local idle_in_transaction_session_timeout='30s'")


def counters():
    return rows("""select relname,pg_stat_get_xact_numscans(oid) searches,
                   pg_stat_get_xact_blocks_fetched(oid) buffers,
                   pg_stat_get_xact_blocks_hit(oid) hits
                   from pg_class where relnamespace='public'::regnamespace and relkind='i'
                   and relname ~ '^(physicality|entity)_' and pg_stat_get_xact_blocks_fetched(oid)>0
                   order by relname""")


def measure(label, sql, repeat=1):
    # Backend-local relation counters may still contain pending statistics
    # from earlier transactions. Use a new backend for each isolated case.
    query("\\connect -\nselect 1")
    begin()
    before = {r["relname"]: r for r in counters()}
    plans = []
    start = host()
    for _ in range(repeat):
        plan = json.loads(query("explain (analyze,buffers,timing off,format json) " + sql))[0]
        plans.append(plan)
    stop = host()
    indexes = counters()
    for row in indexes:
        for key in ("searches", "buffers", "hits"):
            row[key] -= before.get(row["relname"], {}).get(key, 0)
            if row[key] < 0:
                raise RuntimeError("counter reset during measurement")
    result = rows(sql)
    query("rollback")
    report["runs"].append(dict(label=label, sql=sql, plans=plans, indexes=indexes, result=result,
                               start=start, stop=stop))
    return result


def paths(ids, lo, hi, mode):
    # The arrays below contain only validated fixed-width IDs read from this DB.
    a = "'{" + ",".join(ids) + "}'::blake3[]"
    bounds = f",{lo}::smallint,{hi}::smallint" if mode == "bounded" else ""
    if mode == "singleton":
        src = f"unnest({a}) with ordinality v(id,pos) cross join lateral laplace_physicalities(array[v.id]) p"
        pos = "v.pos"
    else:
        src = f"laplace_physicalities({a}{bounds}) p"
        pos = "p.ordinal"
    return (f"select count(*) n,count(distinct {pos}) positions,"
            f"count(*) filter(where p.entity=({a})[{pos}] and p.tier between {lo} and {hi}) valid "
            f"from {src}")


def presence():
    # Same transport and results in every pass. Include serialization and verification.
    # A call here is a psql request, not a measurement of the Engine's binary protocol.
    begin()
    found = rows("""select t.entity from generate_series(0,4095) n cross join lateral
        (select entity from physicality_t3 where entity >= laplace_id('presence '||n::text)
         order by entity limit 1) t order by n""")
    ids = [x["entity"] for x in found]
    if len(ids) != 4096 or not all(re.fullmatch("[a-f0-9]{32}", x) for x in ids):
        raise ValueError("Cannot construct a complete tier-3 sample")
    report["presence_ids"] = ids
    report["distinct"] = len(set(ids))
    report["server"] = rows("""select now(),current_database(),version(),pg_backend_pid(),
        (select distinct probin from pg_proc where proname='laplace_present_ids_tier') module""")
    sizes = [1, 16, 128, 4096]
    # None of the 4096 observed tier-3 IDs should qualify at tier 2.
    def probe(group, tier):
        param = "'{" + ",".join(group) + "}'::blake3[]"
        reply = query(f"select ordinal from laplace_present_ids_tier({param},{tier}::smallint)")
        return sorted(map(int, reply.splitlines()))

    if probe(ids, 2) or probe(ids, 3) != list(range(1, len(ids)+1)):
        raise ValueError("Tier filter or coverage check failed")
    for trial in range(args.repeats):
        for width in (sizes if trial % 2 == 0 else sizes[::-1]):
            start = host()
            positions = []
            for pos in range(0, len(ids), width):
                positions.extend(pos+i for i in probe(ids[pos:pos+width], 3))
            stop = host()
            if positions != list(range(1, len(ids)+1)):
                raise ValueError("Changed ordinal coverage")
            report["runs"].append(dict(trial=trial, width=width, calls=len(ids)//width,
                                       valid=len(positions), start=start, stop=stop,
                                       ms=1000*(stop["t"]-start["t"])))
    query("rollback")


def audit():
    begin()
    report["identity"] = rows("""select now(),version(),current_database(),pg_postmaster_start_time(),
        (select stats_reset from pg_stat_database where datname=current_database()) stats_reset,
        (select extversion from pg_extension where extname='laplace') extension,
        (select array_agg(distinct probin) from pg_proc where proname like 'laplace_%'
         and probin is not null) modules, 'entity'::regclass::oid entity_oid,
         'physicality'::regclass::oid physicality_oid""")
    report["settings"] = rows("""select name,setting,unit from pg_settings where name in
        ('block_size','shared_buffers','max_locks_per_transaction','max_parallel_workers_per_gather',
         'gin_pending_list_limit','gin_fuzzy_search_limit','track_io_timing','pg_stat_statements.track')""")
    report["tables"] = rows("""select inhparent::regclass as parent,c.relname,c.reltuples::bigint estimate,
         pg_table_size(c.oid) table_bytes,pg_indexes_size(c.oid) index_bytes,
         pg_get_expr(relpartbound,c.oid) bounds from pg_inherits join pg_class c on c.oid=inhrelid
         where inhparent in ('entity'::regclass,'physicality'::regclass,'attestation'::regclass,
         'consensus'::regclass) order by 1,2""")
    report["indexes"] = rows("""select i.indexrelname,pg_relation_size(i.indexrelid) bytes,i.idx_scan,
         i.idx_tup_read,i.idx_tup_fetch,b.idx_blks_read,b.idx_blks_hit,pg_get_indexdef(i.indexrelid) ddl
         from pg_stat_user_indexes i join pg_statio_user_indexes b using(indexrelid)
         where i.relname ~ '^(physicality|entity|attestation|consensus)_' order by 1""")
    report["pending"] = rows("""select indexrelid::regclass,pending_pages from laplace_pending_gin_indexes(
         array(select inhrelid from pg_inherits where inhparent='physicality'::regclass),0)""")
    report["statements"] = rows("""select queryid,stats_since,toplevel,calls,rows,total_exec_time,
         mean_exec_time,shared_blks_read,shared_blks_hit,shared_blk_read_time,shared_blks_dirtied,
         wal_bytes,parallel_workers_launched,substring(query,'(?i)(laplace_[a-z_]+)') op
         from pg_stat_statements where dbid=(select oid from pg_database where datname=current_database())
         and query ~* 'laplace_(merge_stage|clean_pending_list|stage_publish_attestations|pending_gin_indexes|present_ids|attest_rivalry_stage)'
         order by total_exec_time desc""")
    report["sample"] = {}
    for level in (1, 3, 8):
        name = "physicality_t" + ("8plus" if level == 8 else str(level))
        for shape, statement in [
            ("local", "select entity,tier from " + name + " limit 128"),
            ("spread", f"""select t.* from generate_series(0,127) n cross join lateral
                (select entity,tier from {name} where entity >= laplace_id('sample '||n::text)
                 order by entity limit 1) t order by n""")]:
            sample = rows(statement)
            if len(sample) != 128 or len({x["entity"] for x in sample}) != 128 or not all(
                    re.fullmatch("[a-f0-9]{32}", x["entity"]) for x in sample):
                raise ValueError("Expected 128 distinct canonical IDs in " + name)
            report["sample"][name + "/" + shape] = sample
    query("rollback")
    for name, sample in report["sample"].items():
        lo, hi = min(r["tier"] for r in sample), max(r["tier"] for r in sample)
        ids = [r["entity"] for r in sample]
        for mode in ("unbounded", "bounded", "singleton"):
            sql = paths(ids, lo, hi, mode)
            # Warm shared buffers separately for each strategy.
            begin()
            query(sql)
            query("rollback")
            result = measure(name + "/" + mode, sql, args.repeats)
            if result != [dict(n=len(ids), positions=len(ids), valid=len(ids))]:
                raise ValueError(f"Path coverage mismatch in {name}/{mode}: {result}")
    dup = measure("duplicate", paths([ids[0]] * 128, lo, hi, "unbounded"), args.repeats)
    if dup != [dict(n=128, positions=128, valid=128)]:
        raise ValueError("Repeated occurrences lost")
    measure("miss", "select count(*) n from laplace_physicalities(array[laplace_id('qzxvpl-945728-lpx')])")
    for word in ("quokka", "king", "qzxvpl-945728-lpx"):
        measure("salience/" + word, f"select tier,df,total from laplace_salience(array[laplace_id('{word}')])", args.repeats)
    for word in ("quokka", "quasar"):
        key = f"array[laplace_id('{word}')]"
        begin()
        n = int(query(f"select count(*) from laplace_holders({key},'{{}}',true,-1::smallint,-1,2::smallint)"))
        query("rollback")
        if n < 2:
            raise ValueError("Insufficient observation holders for " + word)
        measure("boundary/" + word, f"""select cap,hub,count(*) returned,count(entity) holders
          from (values ({n-1}),({n}),({n+1})) v(cap) cross join lateral
          laplace_holders({key},'{{}}',true,-1::smallint,cap,2::smallint) group by 1,2 order by 1""")
    for word in ("quokka", "quasar", "king", "chess", "France"):
        key = f"decode(laplace_id('{word}')::text,'hex')"
        for scope in ("default", "4", "255"):
            extra = "" if scope == "default" else f",{scope}::smallint,2048"
            measure("peers/" + word + "/" + scope,
                    f"select encode(peer_id,'hex') id,co_paths,salience from laplace_entity_cooccurrence({key},24,0{extra})")
    for angular in ("false", "true"):
        measure("knn/" + angular, f"""select ordinal,id,tier,distance from laplace_knn4d(
            (select coord from entity where id=laplace_id('quokka')),16,{angular})""", args.repeats)


try:
    if args.presence:
        presence()
    else:
        audit()
finally:
    psql.stdin.close()
    status = psql.wait()
    report["psql_exit"] = status
    print(json.dumps(report, indent=2))
if status:
    raise SystemExit(status)
