"""Locate selected claims in a checked inspect_imports.sql export. Preserve ordinal paths and runs."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path


def placements(report, inventory, export, wanted):
    files = inventory["files"]
    witness = report["witness"]
    if (report["source"] != inventory["source"] or len(files) != report["files"]
            or report["source_check"]["files"] != report["modules"]):
        raise ValueError("Inconsistent source reports")
    locations = defaultdict(list)
    seen = set()
    with export.open(encoding="utf-8-sig") as f:
        if next(f).strip().split("|") != ["source", report["database"], witness, report["collection"]]:
            raise ValueError("Export and verification disagree")
        for line in f:
            kind, *row = line.rstrip("\n").split("|")
            if kind == "file":
                start, run, file_id, body = row
                for at in range(int(start), int(start)+int(run)):
                    if at in seen or not 1 <= at <= len(files):
                        raise ValueError(f"Bad file position {at}")
                    seen.add(at)
                    path, sha256, expected = files[at-1]
                    if body != expected:
                        raise ValueError(f"Unmatched reading at {path}")
                    locations[body].append((at, path, file_id, sha256))
            elif kind == "place":
                body, path, run, claim = row
                if claim in wanted:
                    if not locations.get(body) or int(run) < 1:
                        raise ValueError(f"Orphan claim {claim}")
                    for ordinal, name, file_id, sha256 in locations[body]:
                        yield (witness, claim, ordinal, name, file_id, sha256, body, path, int(run))
        if len(seen) != len(files):
            raise ValueError("Partial export")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("report", "inventory", "export", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--index", type=Path, help="reading_index.sql CSV for this source")
    parser.add_argument("--ranked", type=Path, help="rank_implementations.py output for both sources")
    parser.add_argument("--checked", type=Path, help="check_intersections.py output for both sources")
    args = parser.parse_args()
    report = json.loads(args.report.read_bytes())
    witness = report["witness"]
    expected = {}

    def add(claim, count):
        if expected.setdefault(claim, count) != count:
            raise ValueError(f"Inconsistent claim count at {claim}")

    if args.index:
        with args.index.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r["witness"] != witness or int(r["matches"]) <= 0:
                    raise ValueError("Unwitnessed or mismatched reading")
                add(r["claim"], int(r["tokens"]))
    if args.ranked:
        data = json.loads(args.ranked.read_bytes())
        for group in list(data["shared"].values()) + [g["instances"] for g in data["groups"]]:
            for row in group:
                if row["witness"] == witness:
                    add(row["claim"], row["occurrences"])
    if args.checked:
        for r in json.loads(args.checked.read_bytes())["readings"]:
            if witness in r["votes"]:
                add(r["claim"], r["votes"][witness])
    if not expected:
        parser.error("Select claims from the index, ranked bodies or shared readings")
    inventory = json.loads(args.inventory.read_bytes())
    observed = Counter()
    result = sorted(placements(report, inventory, args.export, expected),
                    key=lambda r: (r[2], tuple(map(int, r[7].split("."))), r[1]))
    for row in result:
        observed[row[1]] += row[-1]
    if observed != expected:
        key = next(k for k, v in expected.items() if observed[k] != v)
        raise ValueError(f"Position counts differ for {key}, {observed[key]} versus {expected[key]}")
    with args.output.open("w", encoding="utf8", newline="") as f:
        out = csv.writer(f)
        out.writerow("witness claim ordinal file file_id sha256 reading path run".split())
        out.writerows(result)
    print(report["source"], len(observed), "claims,", sum(observed.values()), "placements")


if __name__ == "__main__":
    main()
