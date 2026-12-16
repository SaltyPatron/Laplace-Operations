"""Recheck ranked body shapes and highest common records against the installed MCP."""
import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import shutil
import subprocess

from acceptance.query_surface import Native
from inspect_witness_paths import index, check_counts


def probe(client, operation, ids):
    def page(chunk):
        response = client.call("op", dict(signature=f"laplace_{operation}(blake3[])",
                                          args=[chunk], max_rows=1024))
        if not response.get("truncated"):
            yield from response["rows"]
        elif len(chunk) > 1:
            half = len(chunk) // 2
            yield from page(chunk[:half])
            yield from page(chunk[half:])
        else:
            raise ValueError(f"Truncated {operation} for {chunk[0]}")
    keys = sorted(set(ids))
    for start in range(0, len(keys), 96):
        yield from page(keys[start:start+96])


def ordered(client, ids):
    result = defaultdict(list)
    for row in probe(client, "constituents", ids):
        result[row["entity"]].append((row["ordinal"], row["child"],
                                      row["run_length"], row["flags"] >> 30 & 7))
    if result.keys() != set(ids):
        raise ValueError("Missing composition")
    for vertices in result.values():
        vertices.sort()
        if [v[0] for v in vertices] != list(range(1, len(vertices)+1)):
            raise ValueError("Ambiguous ordered path")
    return result


def labels(client, ids):
    return {r["entity"]: r["content"] for r in probe(client, "text_batch", ids)}


def check_shapes(client, ranked):
    bodies = {i["body"] for g in ranked["groups"] for i in g["instances"]}
    vectors = ordered(client, bodies)
    for group in ranked["groups"]:
        slot = group["slot"]
        fixed, changes = set(), set()
        for body in {row["body"] for row in group["instances"]}:
            path = vectors[body]
            if len(path) != group["width"] or not 1 <= slot <= len(path):
                raise ValueError(f"Wrong width or slot at {body}")
            fixed.add(tuple((n, None if n == slot else child, run) for n, child, run, _ in path))
            changes.add(path[slot-1][1])
        if len(fixed) != 1 or len(changes) != group["distinct"] or len(changes) < 2:
            raise ValueError(f"Group failed ordered comparison at {group['fixed']}")
    return dict(bodies=labels(client, bodies | ranked["shared"].keys()), paths=vectors)


def direct_votes(args, ids, witnesses):
    # attested_series also projects inherited support. A projected series
    # cannot establish that the wrapping record is itself a voted claim.
    readings = defaultdict(dict)
    if not all(re.fullmatch("[0-9a-f]{32}", k) for k in ids | witnesses):
        raise ValueError("Invalid record or witness")
    sql = """BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT claim,witness,games FROM attestation
        WHERE claim=ANY(:'ids'::blake3[]) AND witness=ANY(:'sources'::blake3[]) AND games>0;
        COMMIT;"""
    proc = subprocess.run(["psql", "-XwqAt", "-v", "ON_ERROR_STOP=1", "-h", args.host,
                           "-d", args.database, "-v", "ids={" + ",".join(sorted(ids)) + "}",
                           "-v", "sources={" + ",".join(sorted(witnesses)) + "}"],
                          text=True, input=sql, stdout=subprocess.PIPE, check=True)
    for row in proc.stdout.splitlines():
        claim, witness, games = row.split("|")
        readings[claim][witness] = int(games)
    return readings


def check_records(client, args, witnesses):
    rows, counts = args.rows, args.counts
    members, widths = index(rows)
    check_counts(counts, members, widths)
    levels = [(tier, key) for key, flags in members.items() if flags[:2] == ("t", "t")
              for tier in widths[key] if tier is not None]
    top = max(t for t, _ in levels)
    records = sorted(key for t, key in levels if t == top)
    vectors = ordered(client, records)
    placements = {(r["entity"], r["tier"]) for r in probe(client, "physicalities", records)}
    readings = defaultdict(list)
    for key in records:
        if (key, top) not in placements or len(vectors[key]) != widths[key][top]:
            raise ValueError(f"Stale physicality for {key}")
        for n, claim, run, role in vectors[key]:
            if role == 1:
                readings[claim].append((key, n, run))
    paths = ordered(client, readings)
    text = labels(client, {part[1] for row in paths.values() for part in row[1:]})
    series = defaultdict(dict)
    votes = direct_votes(args, set(records) | set(readings), witnesses)
    for v in probe(client, "attested_series", set(records) | readings.keys()):
        if v["witness"] and v["games"] > 0 and v["trunk"] in witnesses:
            series[v["claim"]][v["trunk"]] = v["games"]
    standings = {v["claim"]: v["matches"] for v in probe(client, "standings", readings)}
    result = []
    for claim, places in readings.items():
        if len(paths[claim]) != 3 or any(v[2] != 1 for v in paths[claim]):
            raise ValueError(f"Not a triple at {claim}")
        (_, subject, *_), (_, relation, *_), (_, target, *_) = paths[claim]
        for key, n, run in places:
            result.append(dict(record=key, tier=top, position=n, run=run, direct=votes[key],
                               record_series=series[key], claim_series=series[claim],
                               subject=subject, claim=claim, predicate=relation, relation=text[relation],
                               object=target, value=text[target], votes=votes[claim],
                               matches=standings.get(claim), subject_in_record=subject in {p[1] for p in vectors[key]}))
    return dict(tier=top, records=records, readings=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ranked", "rows", "counts", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--lpm", default=shutil.which("lpm"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--database", default="laplace")
    args = parser.parse_args()
    data = json.loads(args.ranked.read_bytes())
    with closing(Native(args.lpm, 120)) as client:
        checked = check_shapes(client, data)
        checked.update(check_records(client, args, set(data["summary"])))
    args.output.write_text(json.dumps(checked, ensure_ascii=False, indent=1) + "\n", encoding="utf8")
    print(len(checked["paths"]), "body paths,", len(checked["records"]), "highest records,",
          len(checked["readings"]), "placed claims")


if __name__ == "__main__":
    main()
