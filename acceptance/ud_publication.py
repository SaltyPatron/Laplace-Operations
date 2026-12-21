"""Reconcile native UD ingestion with CoNLL-U inputs and the installed desktop substrate."""
import argparse
import json
from pathlib import Path
import re

from installed_parity import desktop
from role_evidence import turn_context
from ud_audit import local_audit


def sql_json(data):
    encoded = json.dumps(data, separators=(",", ":")).encode().hex()
    return f"convert_from(decode('{encoded}','hex'),'UTF8')::jsonb"


def readback(report, journal, query, witness):
    """Check stored files and publication independently of client progress."""
    files = report["files"]
    seen = {}
    reused = 0
    terminal = None
    first = None
    for line in journal.read_text(encoding="utf-8-sig").splitlines():
        event = json.loads(line)
        if not first:
            first = event
            if first["event"] != "inventory" or first.get("scope") != "recipe":
                raise ValueError("Expected a native recipe inventory")
        if terminal and terminal["event"] in ("complete", "failed"):
            raise ValueError("Event after run termination")
        if event["source"] != "universal-dependencies" or first["run_id"] != event["run_id"]:
            raise ValueError("Unexpected source or mixed runs")
        if event["event"] in ("file-composed", "file-known"):
            path = Path(event["file"])
            name = path.relative_to(next(p for p in path.parents if p.name == "UD-Treebanks")).as_posix()
            if name not in files or name in seen or not re.fullmatch("[0-9a-f]{32}", event["file_id"]):
                raise ValueError(f"Unexpected file event for {name}")
            if event["file_bytes"] != report["file_bytes"][name]:
                raise ValueError(f"Input size differs from journal for {name}")
            seen[name] = [event["file_id"], event["records"]]
            reused += event["event"] == "file-known"
        terminal = event
    if not first:
        raise ValueError("Empty journal")
    ids = [seen[name][0] for name in sorted(seen)]
    result = query(f"""
        WITH RECURSIVE input AS MATERIALIZED (
            SELECT array(SELECT jsonb_array_elements_text({sql_json(ids)})::blake3) AS ids),
        -- Native LP_M_RUN_BITS=30, LP_M_SAID_BITS=3. File content can be
        -- one RECORD (2) or nested HOLDS (5) blocks, with repeated vertices.
        nodes(file,child,role,n) AS (
            SELECT c.entity,c.child,(c.flags>>30)&7,c.run_length::bigint
            FROM input CROSS JOIN LATERAL laplace_constituents(ids) c WHERE c.ordinal=2
            UNION ALL
            SELECT p.file,q.id,q.role,p.n*q.n
            FROM nodes p CROSS JOIN LATERAL (
                SELECT CASE WHEN ((c.flags>>30)&7)=5 THEN c.child END AS id,
                       (c.flags>>30)&7 AS role,sum(c.run_length) AS n
                FROM laplace_constituents(ARRAY[p.child]) c GROUP BY 1,2
            ) q WHERE p.role=5),
        bodies AS MATERIALIZED (
            SELECT file,CASE WHEN bool_and(role IN (2,5)) THEN sum(n) FILTER(WHERE role=2) END AS n
            FROM nodes GROUP BY file),
        sources AS MATERIALIZED (
            SELECT w.witness,(laplace_parts(s.path))[2] bundle
            FROM laplace_witnesses_named() w CROSS JOIN LATERAL laplace_physicalities(ARRAY[w.witness]) s
            WHERE w.name={sql_json(witness)} #>> '{{}}')
        SELECT json_build_object('generation',(
            SELECT d.oid::text||'/'||e.oid::text||'/'||a.oid::text
            FROM pg_database d,pg_extension e JOIN pg_class a
              ON a.relnamespace=e.extnamespace AND a.relname='attestation'
            WHERE d.datname=current_database() AND e.extname='laplace'),
            'records',(SELECT json_object_agg(file::text,n) FROM bodies),
            'sources',(SELECT json_object_agg(witness::text,laplace_parts(f.path))
            FROM sources CROSS JOIN LATERAL laplace_physicalities(ARRAY[bundle]) f))""")
    if result["generation"] != first["substrate_generation"]:
        raise ValueError("Journal is for a different substrate generation")
    bodies = result["records"] or {}
    different = {k: [files[k][1], n, bodies.get(handle)] for k,(handle,n) in seen.items()
                 if files[k][1] != n or n != bodies.get(handle)}
    matching = [key for key, stored in (result["sources"] or {}).items()
                if len(ids) == len(files) and ids == stored]
    out = dict(run=first["run_id"], last_event=terminal["event"], raw_files=len(files),
               composed=len(seen)-reused, reused=reused, matching_counts=len(seen)-len(different),
               discrepancies=different,
               registered_roots=len(result["sources"] or {}), matching_roots=matching)
    # A replay can admit zero new claims. Require the exact published root and
    # measured evidence from this substrate even on an unchanged replay.
    out["complete"] = (terminal["event"] == "complete" and not terminal.get("error")
                       and first["files_total"] == terminal["files_done"] == terminal["files_total"] == len(files)
                       and first["bytes_total"] == terminal["bytes_done"] == terminal["bytes_total"]
                       == sum(report["file_bytes"].values())
                       and len(matching) == 1 and matching[0] == terminal.get("source_id")
                       and not different and terminal.get("attestations_measured") is True)
    if len(matching) != 1:
        return out
    metadata = query(f"""
        SELECT json_object_agg(entity::text, json_build_array(pathname, filename, is_file))
        FROM laplace_file_metadata(array(SELECT jsonb_array_elements_text({sql_json(ids)})::blake3))""")
    out["incorrect_metadata"] = [name for name,(handle,_) in seen.items()
        if metadata.get(handle) != [name.split("/", 1)[1], Path(name).name, True]]
    out["complete"] &= not out["incorrect_metadata"]
    if not report["forms"]:
        raise ValueError("No forms selected for evidence verification")
    pairs = [(form,tag,n.get(tag,0)) for form,n in report["forms"].items() for tag in report["upos"] if tag != "_"]
    out["lexical"] = query(f"""
        WITH probes AS MATERIALIZED (SELECT v->>0 AS form,v->>1 AS tag,(v->>2)::bigint AS expected,
            laplace_compose(ARRAY[laplace_text_id(v->>0),laplace_text_id(v->>1)]) AS claim
            FROM jsonb_array_elements({sql_json(pairs)}) v),
        observed AS (SELECT p.form,p.tag,p.expected,coalesce(sum(a.tokens),0) AS tokens,max(c.matches) AS matches
            FROM probes p LEFT JOIN attestation a ON a.claim=p.claim AND a.witness='{matching[0]}'::blake3
            LEFT JOIN consensus c ON c.claim=p.claim GROUP BY p.form,p.tag,p.expected)
        SELECT json_build_object('checked',count(*),'supported',count(*) FILTER(WHERE expected>0),
            'mismatches',coalesce(json_agg(o) FILTER(WHERE tokens<>expected OR
                (expected>0 AND coalesce(matches,0)=0)), '[]'::json)) FROM observed o""")
    out["complete"] &= not out["lexical"]["mismatches"] and out["lexical"]["supported"] > 0
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local ingest root")
    parser.add_argument("journal", type=Path, help="Native JSONL run")
    parser.add_argument("--form", action="append", required=True,
                        help="Check the exact raw counts and stored testimony for this word and all UPOS tags")
    parser.add_argument("--archive", action="store_true")
    args = parser.parse_args()
    config = desktop()
    _, share, _, _, query = turn_context(config)
    source = (share / "recipes/universal-dependencies/source").read_text(encoding="utf8")
    witness, = re.findall("^witness (.+)$", source, re.M)
    report = local_audit(args.root, args.form, args.archive)
    checked = readback(report, args.journal, query, witness)
    print(json.dumps(dict(host=config["host"], database=config["db"], revisions=config["revisions"],
                          release=report["release"], counts=report["counts"],
                          archive=report.get("archive_check"), **checked), sort_keys=True))
    return int(not checked["complete"])


if __name__ == "__main__":
    raise SystemExit(main())
