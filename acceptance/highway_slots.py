"""Compare Highway slot identity across manifest directories or Native commits.

Example: python acceptance/highway_slots.py 6caf37dd057f b066a5540b6c
A status transition is reported separately from a changed ID or bank layout.
"""
import argparse
import csv
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys

NATIVE = Path(__file__).resolve().parents[2] / "Laplace-Native"


def manifest(source):
    directory = Path(source)
    if directory.is_dir():
        def read(relative):
            return (directory / relative).read_text(encoding="utf-8-sig")
    else:
        if not re.fullmatch("[0-9a-fA-F]{7,40}", source):
            raise ValueError("Expected a manifest directory or Native commit ID")
        def read(relative):
            return subprocess.check_output(["git", "-C", str(NATIVE), "show", source + ":manifest/" + relative],
                                           encoding="utf-8-sig")

    def rows(relative, key):
        result = {}
        lines = (line for line in StringIO(read(relative)) if not line.startswith("#"))
        for row in csv.DictReader(lines, delimiter="\t"):
            index = row[key]
            if not index or index in result:
                raise ValueError(f"Invalid or duplicate {key} {index} in {relative}")
            result[index] = row
        return result

    banks = rows("banks.tsv", "bank")
    names = set(rows("slots/lists.tsv", "list")) | {row["list"] for row in banks.values()}
    if any(not re.fullmatch("[A-Za-z0-9_-]+", name) for name in names):
        raise ValueError("Invalid list name in manifest")
    return banks, {name: rows(f"slots/{name}.tsv", "slot") for name in sorted(names)}


def compare(first, second):
    banks, slots = first
    new_banks, new_slots = second
    result = {}
    for name in sorted(slots.keys() | new_slots.keys()):
        old, new = slots.get(name, {}), new_slots.get(name, {})
        reassigned = []
        transitions = []
        for index in sorted(old, key=int):
            if index not in new or any(old[index][k] != new[index][k] for k in ("id", "key")):
                reassigned.append(index)
            elif old[index]["status"] != new[index]["status"]:
                transitions.append([index, old[index]["status"], new[index]["status"]])
        result[name] = dict(previous=len(old), current=len(new), reassigned_or_missing=reassigned,
                            status_changes=transitions)
    changed = sorted(name for name in banks if banks[name] != new_banks.get(name))
    return dict(changed_banks=changed, lists=result,
                identities_preserved=not changed and not any(s["reassigned_or_missing"] for s in result.values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("previous")
    cli.add_argument("current", nargs="?", default=str(NATIVE / "manifest"))
    args = cli.parse_args()
    report = compare(manifest(args.previous), manifest(args.current))
    print(json.dumps(report))
    sys.exit(int(not report["identities_preserved"]))
