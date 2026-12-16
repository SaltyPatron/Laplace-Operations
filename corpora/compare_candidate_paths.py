"""Find exact handles in two published DAGs before admitting other source files.

Supply one --candidate NAME PATHS ROOTS for each native --entities --trunks run.
Paths are stdout and file trunks are stderr. This measures structural reuse
within file bodies. Registrations and unplaced diagnostic IDs are excluded.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

from verify_comment_formulas import read_paths


def candidate(paths, roots):
    edges = read_paths(paths)
    sources = {}
    for line in roots.read_text(encoding="utf-8-sig").splitlines():
        if not line.startswith("  trunk "):
            continue
        match = re.fullmatch(r"  trunk ([0-9a-f]{32})  (.+)", line)
        if not match:
            raise ValueError(f"Unexpected trunk in {roots}")
        key, filename = match.groups()
        if filename in sources or key not in edges:
            raise ValueError(f"Repeated file or missing path for {filename}")
        sources[filename] = key
    if not sources:
        raise ValueError(f"No file roots in {roots}")
    pending = list(sources.values())
    seen = set()
    while pending:
        key = pending.pop()
        if key not in seen:
            seen.add(key)
            pending.extend(child for child, run in edges.get(key, ()))
    return sources, seen, seen.intersection(edges)


def lookup(args, keys):
    # Repeating both roots as the third group includes one-sided matches.
    # Restrict results to candidate IDs in the same read snapshot. The
    # native walk retains sole responsibility for witness membership.
    candidates = ",".join(sorted(keys))
    sql = f"""
    BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
    SET LOCAL enable_nestloop=off;
    SET LOCAL jit=off;
    WITH wanted AS MATERIALIZED (
      SELECT unnest('{{{candidates}}}'::blake3[]) AS id
    ), hits AS MATERIALIZED (
      SELECT x.id,x.in_first,x.in_second,x.has_path
      FROM laplace_witness_intersections(ARRAY[:'a'::blake3], ARRAY[:'b'::blake3],
                                         ARRAY[:'a'::blake3,:'b'::blake3]) x
      JOIN wanted USING(id)
    )
    SELECT h.id,h.in_first,h.in_second,h.has_path,p.tier
    FROM hits h LEFT JOIN LATERAL (
      SELECT tier FROM physicality WHERE entity=h.id OFFSET 0
    ) p ON h.has_path;
    COMMIT;
    """
    result = subprocess.run(["psql", "-XwqAt", "-h", args.host, "-d", args.database,
                             "-v", "ON_ERROR_STOP=1", "-v", f"a={args.first}", "-v", f"b={args.second}"],
                            input=sql, check=True, text=True, stdout=subprocess.PIPE)
    hits = {}
    for line in result.stdout.splitlines():
        key, a, b, path, tier = line.split("|")
        flags = a == "t", b == "t"
        if not any(flags) or key not in keys or (path == "t") != bool(tier):
            raise ValueError(f"Inconsistent membership for {key}")
        group = "both" if all(flags) else "first_only" if flags[0] else "second_only"
        entry = hits.setdefault(key, dict(group=group, tiers=[]))
        if group != entry["group"] or (tier and int(tier) in entry["tiers"]):
            raise ValueError(f"Inconsistent placement for {key}")
        if tier:
            entry["tiers"].append(int(tier))
    return hits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--database", default="laplace")
    parser.add_argument("--first", required=True)
    parser.add_argument("--second", required=True)
    parser.add_argument("--candidate", action="append", nargs=3, required=True,
                        metavar=("NAME", "PATHS", "ROOTS"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.first == args.second or not all(re.fullmatch("[0-9a-f]{32}", s) for s in (args.first, args.second)):
        parser.error("Select two distinct witness IDs")
    inputs = {}
    for name, paths, roots in args.candidate:
        if name in inputs:
            parser.error("Repeated candidate name")
        inputs[name] = candidate(Path(paths), Path(roots))
    hits = lookup(args, set.union(*(keys for _, keys, _ in inputs.values())))
    report = dict(host=args.host, database=args.database, first=args.first, second=args.second, candidates={})
    for name, (sources, keys, paths) in inputs.items():
        summary = {}
        for group in ("first_only", "second_only", "both"):
            shared = sorted(k for k in keys & hits.keys() if hits[k]["group"] == group)
            if any((k in paths) != bool(hits[k]["tiers"]) for k in shared):
                raise ValueError(f"Missing path in {name} or database")
            tiers = Counter(t for k in shared for t in hits[k]["tiers"])
            summary[group] = dict(ids=len(shared), compositions=len(paths.intersection(shared)),
                                  tiers=dict(sorted(tiers.items())), handles=shared)
        print(name, len(sources), len(keys), len(paths), {g: v["compositions"] for g, v in summary.items()})
        report["candidates"][name] = dict(files=sources, ids=len(keys), compositions=len(paths), overlap=summary)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
