"""Reconcile audit_math_testimony.sql and check one live example per witness/role."""
import argparse
import csv
import json
import shutil
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from acceptance.query_surface import Native


def reconcile(rows):
    by_source = defaultdict(list)
    for item in rows:
        if not item["predicate"] or not item["example"] or not item["relation"]:
            raise ValueError(f"Missing reading or non-triple in {item['witness']}")
        by_source[item["witness"]].append(item)
    if not by_source:
        raise ValueError("No readings")
    totals = {}
    for witness, group in by_source.items():
        if len({row["predicate"] for row in group}) != len(group):
            raise ValueError(f"Repeated grouping for {witness}")
        def total(key):
            return sum(int(row[key]) for row in group)
        for key in ("rows", "games", "tokens"):
            expected = {int(row["expected_" + key]) for row in group}
            if expected != {total("claim_rows" if key == "rows" else key)}:
                raise ValueError(f"{witness} does not reconcile on {key}")
        totals[witness] = {key: total(key) for key in (
            "claim_rows", "games", "tokens", "positioned", "other_outcomes", "overrides")}
    return totals


def verify(client, rows):
    def op(name, ids):
        response = client.call("op", dict(signature=f"laplace_{name}(blake3[])",
                                          args=[sorted(set(ids))], max_rows=1024))
        if response.get("truncated"):
            raise ValueError(f"Truncated {name}")
        return response["rows"]

    examples = [row["example"] for row in rows]
    paths = defaultdict(list)
    for part in op("constituents", examples):
        paths[part["entity"]].append(part)
    labels = {r["entity"]: r["content"] for r in op("text_batch", (r["predicate"] for r in rows))}
    testimony = {(r["claim"], r["trunk"]): r for r in op("attested_series", examples)}
    standings = {r["claim"]: r for r in op("standings", examples)}
    for row in rows:
        claim, source = row["example"], row["witness"]
        parts = sorted(paths[claim], key=lambda part: part["ordinal"])
        if ([(p["ordinal"], p["run_length"]) for p in parts] != [(1, 1), (2, 1), (3, 1)]
                or parts[1]["child"] != row["predicate"]
                or labels[row["predicate"]] != row["relation"]):
            raise ValueError(f"Ordered predicate mismatch for {claim}")
        evidence = testimony.get((claim, source))
        if not evidence or not evidence["witness"] or evidence["games"] <= 0:
            raise ValueError(f"Missing witness for {claim} from {source}")
        if claim not in standings or standings[claim]["matches"] <= 0:
            raise ValueError(f"Missing standing for {claim}")
        yield dict(witness=source, claim=claim, subject=parts[0]["child"],
                   relation=row["relation"], object=parts[2]["child"],
                   games=evidence["games"], tokens=evidence["tokens"],
                   position=evidence["position"], matches=standings[claim]["matches"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--lpm", default=shutil.which("lpm"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    totals = reconcile(rows)
    with closing(Native(args.lpm, 120)) as client:
        examples = list(verify(client, rows))
    args.output.write_text(json.dumps(dict(totals=totals, examples=examples), indent=2) + "\n",
                           encoding="utf-8")
    print(f"{len(totals)} reconciled witnesses, {len(examples)} ordered examples with testimony and standing")


if __name__ == "__main__":
    main()
