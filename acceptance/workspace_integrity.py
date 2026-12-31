"""Read a workspace trunk from PostgreSQL and check it against an independent checkout.

Database output is hashed on the server. No source text or credentials go into
the result. The batch size controls transport only. No ingestion or DDL.
"""
import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ID = re.compile(r"[0-9a-f]{32}\Z")


def array(ids):
    if not all(ID.fullmatch(key) for key in ids):
        raise ValueError("invalid content id")
    return "'{" + ",".join(ids) + "}'::blake3[]"


class Snapshot:
    def __enter__(self):
        conn = os.environ["LAPLACE_CONNINFO"]
        if re.search(r"password\s*=|://[^/@]+@", conn, re.I):
            raise ValueError("use libpq credential storage or integrated authentication")
        self.process = subprocess.Popen([os.environ.get("PSQL", "psql"), "-XqAtw", "-v", "ON_ERROR_STOP=1", "-d", conn],
            env=dict(os.environ, PGCLIENTENCODING="UTF8"),
            text=True, encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.rows("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return self

    def rows(self, query):
        self.process.stdin.write(query + ";\n\\echo done\n")
        self.process.stdin.flush()
        result = []
        for line in self.process.stdout:
            if line.strip() == "done":
                return result
            result.append(json.loads(line))
        raise RuntimeError("database read failed")

    def __exit__(self, *exc):
        self.process.stdin.close()
        self.process.wait()
        self.process.stdout.close()


def inventory(root, requested=None):
    """Compare only repository files. Never read a path supplied by a witness."""
    files = {}
    source = root / "Laplace-Engine/recipes/workspace-code/source"
    repos = re.findall(r"^files \$LAPLACE_SRC/([\w.-]+)$", source.read_text(encoding="utf-8"), re.M)
    for repo in repos:
        if repo.casefold() == "laplace-refactor" or repo in (".", ".."):
            raise ValueError("unexpected workspace recipe path")
        if requested is not None and not any(key.startswith(repo + "/") for key in requested):
            continue
        base = (root / repo).resolve()
        if base.parent != root or base.name != repo or not (base / ".git").exists():
            raise ValueError(f"missing workspace repository {repo}")
        listing = subprocess.check_output(["git", "-C", str(base), "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
        for name in listing.decode("utf-8").split("\0"):
            if requested is not None and repo + "/" + name not in requested:
                continue
            if not name or any(part.startswith(".") for part in Path(name).parts[:-1]):
                continue
            path = base / name
            if path.is_file() and path.resolve().is_relative_to(base):
                files[repo + "/" + name] = path
    return files


def workspace_witnesses(db):
    return db.rows("SELECT to_json(witness) FROM laplace_witnesses_named() WHERE name='Laplace Workspace'")


def files_at(db, root):
    # Source record followed by the file collection. Preserve physical ordinals.
    return db.rows(f"""
    WITH root AS MATERIALIZED (SELECT * FROM laplace_physicalities({array([root])})),
    tree AS MATERIALIZED (
      SELECT p.* FROM root r CROSS JOIN LATERAL laplace_physicalities(laplace_parts(r.path)) p
      WHERE p.ordinal > 1),
    files AS MATERIALIZED (
      SELECT f.* FROM tree t CROSS JOIN LATERAL laplace_physicalities(laplace_parts(t.path)) f)
    SELECT json_build_array(ordinal,entity,tier,mask,entity=laplace_compose(laplace_parts(path)),
        pg_column_size(path),laplace_path_length(path)) FROM files ORDER BY ordinal""")


def check_heights(db, root):
    # Check the stored source, collection and every file root. Repeated edges
    # are preserved. A missing child is a leaf only if Tier 0 resolves it.
    rows = db.rows(f"""WITH source AS MATERIALIZED (
    SELECT * FROM laplace_physicalities({array([root])})),
    spine AS MATERIALIZED (
      SELECT p.* FROM laplace_physicalities((SELECT laplace_parts(path) FROM source)) p),
    files AS MATERIALIZED (
      SELECT p.* FROM laplace_physicalities((SELECT laplace_parts(path) FROM spine WHERE ordinal=2)) p),
    parents AS MATERIALIZED (
      SELECT entity,tier,path FROM source UNION ALL SELECT entity,tier,path FROM spine WHERE ordinal=2
      UNION ALL SELECT entity,tier,path FROM files),
    edges AS MATERIALIZED (SELECT p.entity,p.tier,unnest(laplace_parts(p.path)) AS child FROM parents p),
    children AS MATERIALIZED (
      SELECT entity,min(tier) lo,max(tier) hi FROM laplace_physicalities(
          ARRAY(SELECT DISTINCT child FROM edges)) GROUP BY entity),
    heights AS (
      SELECT e.entity,e.tier,max(c.hi) AS highest,
        count(*) FILTER (WHERE c.hi IS NULL AND laplace_codepoint(e.child) IS NULL) missing,
        count(*) FILTER (WHERE c.hi<>c.lo) ambiguous
      FROM edges e LEFT JOIN children c ON c.entity=e.child GROUP BY e.entity,e.tier)
    SELECT json_build_array(count(*),sum(missing),sum(ambiguous),
      count(*) FILTER (WHERE tier<>coalesce(highest,0)+1),min(tier),max(tier)) FROM heights""")
    checked, missing, ambiguous, wrong, low, high = rows[0]
    return dict(parents=checked, unresolved_children=missing, multiple_child_tiers=ambiguous,
                tier_mismatches=wrong, minimum=low, maximum=high)


def deepest_path(db, key):
    # Follow one maximum-height branch. Each step must drop exactly one tier.
    # The strictly decreasing recurrence also terminates on a malformed cycle.
    rows = db.rows(f"""WITH RECURSIVE branch(id,tier,path,ordinal) AS (
    SELECT entity,tier,path,ordinal FROM laplace_physicalities({array([key])})
    UNION ALL
    SELECT x.entity,x.tier,x.path,x.ordinal FROM branch b CROSS JOIN LATERAL (
        SELECT entity,tier,path,ordinal FROM laplace_physicalities(laplace_parts(b.path))
        WHERE tier < b.tier ORDER BY tier DESC,ordinal,entity LIMIT 1
    ) x
)
SELECT json_build_object('id',id,'tier',tier,'ordinal',ordinal,'children',cardinality(laplace_parts(path)),
    'hash_ok',laplace_compose(laplace_parts(path))=id,
    'first', (laplace_parts(path))[1], 'last',(laplace_parts(path))[cardinality(laplace_parts(path))],
    'first_cp',laplace_codepoint((laplace_parts(path))[1]), 'last_cp',laplace_codepoint((laplace_parts(path))[cardinality(laplace_parts(path))]))
FROM branch ORDER BY tier DESC""")
    ok = bool(rows) and all(row["hash_ok"] and row["tier"] == len(rows)-i
                           for i, row in enumerate(rows))
    ok = ok and rows[-1]["first_cp"] is not None
    return {"file": key, "verified": ok, "compositions": len(rows), "branch": rows}


def verify_file_dag(db, root):
    """Check all distinct descendants once, preserving the order and multiplicity of every edge."""
    tiers, edges = {}, {}
    frontier = {root}
    missing, ambiguous, broken = set(), set(), set()
    payload = 0
    while frontier:
        children = set()
        rows = db.rows(f"""WITH requested AS MATERIALIZED (SELECT {array(sorted(frontier))} AS ids),
        paths AS MATERIALIZED (
           SELECT entity,tier,laplace_parts(path) parts,pg_column_size(path) bytes
           FROM laplace_physicalities((SELECT ids FROM requested)))
        SELECT json_build_array(k, p.tier, p.parts, p.bytes, k=laplace_compose(p.parts),
                   CASE WHEN p.tier IS NULL THEN laplace_codepoint(k) END)
        FROM requested r CROSS JOIN LATERAL unnest(r.ids) k LEFT JOIN paths p ON p.entity=k""")
        for key, tier, parts, size, intact, cp in rows:
            if key in tiers:
                ambiguous.add(key)
                continue
            if tier is None and cp is None:
                missing.add(key)
            tiers[key] = tier or 0
            if tier is not None:
                if not intact or not parts or len(parts) < 2:
                    broken.add(key)
                edges[key] = parts or []
                children.update(edges[key])
                payload += size
        frontier = children.difference(tiers)
    wrong = [key for key, parts in edges.items() if tiers[key] != 1 + max((tiers[k] for k in parts), default=0)]
    problems = dict(missing=sorted(missing), ambiguous=sorted(ambiguous), broken=sorted(broken), wrong_height=sorted(wrong))
    return dict(verified=not any(problems.values()), distinct_ids=len(tiers), parents=len(edges),
                child_occurrences=sum(map(len, edges.values())), path_value_bytes=payload, **problems)


def parser_depth(path):
    # Only persist structural measurements. Tree-sitter counts named nodes
    # and the grammar root, while the DAG folds unary edges and includes text.
    engine = os.environ["LAPLACE_ENGINE"]
    result = subprocess.run([engine, "tree", "-s", "workspace-code", "-n", str(2**31-1), str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    selected = re.search(rb"^recipe ([^,\r\n]+), grammar ([^\r\n]+)", result.stdout, re.M)
    details = {"source": "workspace-code", "exit": result.returncode}
    if selected:
        details.update(recipe=selected[1].decode(), grammar=selected[2].decode())
    pattern = re.compile(rb"^( *)(?:[^()]*?)\(([^)]+)\) \[(\d+), (\d+)\]")
    nodes = [m for line in result.stdout.splitlines() if (m := pattern.match(line))]
    if not selected or not nodes or result.returncode:
        return {**details, "parsed": False}
    return {**details, "parsed": True, "printed_nodes": len(nodes), "max_depth": max(len(m[1])//2 for m in nodes),
            "engine_sha256": hashlib.sha256(Path(engine).read_bytes()).hexdigest()}


def compare(db, batch, sources):
    rows = db.rows(f"""
        SELECT json_build_array(file, file_path, octet_length(source_text),
                encode(sha256(pg_catalog.textsend(source_text)),'hex'),
                position(decode('00','hex') in pg_catalog.textsend(source_text)))
        FROM laplace_code_symbols({array(batch)},true) WHERE source_text IS NOT NULL""")
    results = {}
    for key, filename, length, digest, nul in rows:
        path = filename.lstrip("/").replace("\\", "/")
        info = dict(path=path, stored_bytes=length, stored_sha256=digest, first_nul=nul or None)
        if path not in sources:
            info["state"] = "no_matching_checkout_path"
        else:
            data = sources[path].read_bytes()
            actual = hashlib.sha256(data).hexdigest()
            info.update(actual_bytes=len(data), actual_sha256=actual)
            info["state"] = "exact" if actual == digest else "differs"
            if actual != digest and path.endswith(".gz") and hashlib.sha256(gzip.decompress(data)).hexdigest() == digest:
                info["state"] = "decompressed_exact"
            if actual != digest and hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == digest:
                info["state"] = "line_endings_changed"
        if key in results:
            raise RuntimeError("multiple text projections for " + key)
        results[key] = info
    check = [k for k, item in results.items() if item["state"] == "differs"]
    if check:
        # A product projection can legitimately differ from packaging. Verify the
        # actual labelled metadata relation before crediting a successful recovery.
        for key, original, digest in db.rows(f"""WITH files AS MATERIALIZED (SELECT entity, (laplace_parts(path))[1] AS metadata
        FROM laplace_physicalities({array(check)})),
      tags AS MATERIALIZED (SELECT entity,unnest(laplace_parts(path)) tag
        FROM laplace_physicalities(ARRAY(SELECT metadata FROM files))),
      content AS MATERIALIZED (SELECT entity,(laplace_parts(path))[2] AS original
        FROM laplace_physicalities(ARRAY(SELECT DISTINCT tag FROM tags))
        WHERE (laplace_parts(path))[1]=laplace_id('packaging'))
    SELECT json_build_array(f.entity,c.original,encode(sha256(textsend(laplace_text(c.original))),'hex'))
    FROM files f JOIN tags t ON f.metadata=t.entity JOIN content c ON c.entity=t.tag"""):
            item = results[key]
            item.update(packaging=original, packaging_sha256=digest)
            if digest == item["actual_sha256"]:
                item["state"] = "packaging_exact"
    return results


def compare_batches(db, files, sources, previous, root, size, workers):
    """One outstanding batch per connection. Keep the receipts in trunk order."""
    batches = iter((start, files[start:start + size]) for start in range(0, len(files), size))

    def read(connection, batch):
        result = {key: previous[key] for _, key, *_ in batch if key in previous and
                  previous[key]["trunk"] == root}
        pending = [row[1] for row in batch if row[1] not in result]
        if pending:
            result.update(compare(connection, pending, sources))
        return result

    if workers == 1:
        for start, batch in batches:
            yield start, batch, read(db, batch)
        return
    token, = db.rows("SELECT to_json(pg_export_snapshot())")
    if not re.fullmatch(r"[0-9a-fA-F-]+", token):
        raise ValueError("invalid PostgreSQL snapshot identifier")
    with ExitStack() as stack:
        pool = [db]
        for _ in range(1, min(workers, (len(files) + size - 1) // size)):
            connection = stack.enter_context(Snapshot())
            connection.rows(f"SET TRANSACTION SNAPSHOT '{token}'")
            pool.append(connection)
        pending = collections.deque()
        with ThreadPoolExecutor(max_workers=len(pool)) as executor:
            for connection in pool:
                start, batch = next(batches)
                pending.append((connection, start, batch, executor.submit(read, connection, batch)))
            while pending:
                connection, start, batch, task = pending.popleft()
                result = task.result()
                upcoming = next(batches, None)
                if upcoming:
                    pending.append((connection, *upcoming, executor.submit(read, connection, upcoming[1])))
                yield start, batch, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--tree", action="store_true", help="compare the deepest file with the configured Engine grammar")
    parser.add_argument("--trunk", help="physical trunk to check even during publication")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--resume", type=Path, help="reuse verified hashes for this same immutable trunk and checkout")
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--workers", type=int, default=1, help="database readers sharing the same snapshot")
    args = parser.parse_args()
    if args.batch < 1 or args.workers < 1:
        parser.error("batch size and worker count must be positive")
    sources = inventory(args.root.resolve())
    previous = {}
    if args.resume:
        with args.resume.open(encoding="utf-8") as receipts:
            for line in receipts:
                item = json.loads(line)
                if item.get("state") not in ("exact", "packaging_exact", "decompressed_exact"):
                    continue
                if "file" not in item or item.get("path") not in sources:
                    continue
                if hashlib.sha256(sources[item["path"]].read_bytes()).hexdigest() == item.get("actual_sha256"):
                    previous[item["file"]] = item
    start = time.monotonic()
    with Snapshot() as db, args.out.open("x", encoding="utf-8") as out:
        witnesses = workspace_witnesses(db)
        if not args.trunk and len(witnesses) != 1:
            raise SystemExit(f"expected one workspace witness, found {len(witnesses)}")
        root = args.trunk or witnesses[0]
        files = files_at(db, root)
        if not files:
            raise SystemExit("no workspace file paths found")
        heights = check_heights(db, root)
        deepest = deepest_path(db, max(files, key=lambda row: row[2])[1])
        if args.tree:
            deepest["dag"] = verify_file_dag(db, deepest["file"])
        summary_path = args.out.with_suffix(".tiers.json")
        print(json.dumps(dict(trunk=root, registered=root in witnesses, files=len(files), **heights)), flush=True)
        stats = collections.Counter()
        seen = set()
        for offset, batch, result in compare_batches(db, files, sources, previous, root, args.batch, args.workers):
            for ordinal, key, tier, mask, intact, size, count in batch:
                item = result.get(key, dict(state="no_rendered_text"))
                item.update(trunk=root, ordinal=ordinal, file=key, tier=tier, mask=mask,
                            root_matches=intact, path_bytes=size, children=count)
                if "path" in item:
                    seen.add(item["path"])
                if key == deepest["file"] and args.tree and item["state"] == "exact":
                    deepest["parser"] = parser_depth(sources[item["path"]])
                stats[item["state"]] += 1
                stats["root_mismatches"] += int(not intact)
                out.write(json.dumps(item) + "\n")
            out.flush()
            if offset % (args.batch * 8) == 0:
                print(json.dumps(dict(checked=offset + len(batch), **stats)), flush=True)
        missing = sorted(set(sources) - seen)
        for key in missing:
            out.write(json.dumps(dict(trunk=root, path=key, state="checkout_only", actual_bytes=sources[key].stat().st_size)) + "\n")
        tiers = sorted(row[2] for row in files)
        summary = dict(trunk=root, registered=root in witnesses, checkout_only=len(missing), files=len(files),
                       files_ge_50=sum(t >= 50 for t in tiers), files_ge_100=sum(t >= 100 for t in tiers),
                       file_median=tiers[(len(tiers)-1)//2], file_p95=tiers[(len(tiers)*95-1)//100],
                       file_p99=tiers[(len(tiers)*99-1)//100], **heights, **stats)
        with summary_path.open("x", encoding="utf-8") as out_summary:
            json.dump(dict(**summary, deepest=deepest), out_summary, indent=2)
        print(json.dumps(dict(**summary, seconds=round(time.monotonic()-start, 2),
                              deepest_verified=deepest["verified"], parser=deepest.get("parser"))), flush=True)
        passed = stats["exact"] + stats["packaging_exact"] + stats["decompressed_exact"]
        return int(not deepest["verified"] or (args.tree and not deepest.get("parser", {}).get("parsed"))
                   or (args.tree and not deepest["dag"]["verified"])
                   or passed != len(files) or stats["root_mismatches"] != 0 or root not in witnesses
                   or heights["parents"] != len(files) + 2 or heights["unresolved_children"] != 0
                   or heights["multiple_child_tiers"] != 0 or heights["tier_mismatches"] != 0)


if __name__ == "__main__":
    sys.exit(main())
