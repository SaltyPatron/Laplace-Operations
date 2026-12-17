"""Rank single-vertex variations from implementation_slots.sql, retaining source claims."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path


def rows(filename, slots):
    csv.field_size_limit(64 * 1024 * 1024)
    with filename.open(encoding="utf-8-sig", newline="") as f:
        table = csv.reader(f)
        if next(table) != "witness claim games subject body width runs candidates".split():
            raise ValueError("Require implementation_slots.sql CSV")
        for witness, claim, games, subject, body, width, runs, keys in table:
            candidates = keys[1:-1].split(",") if keys else ["NULL"] * len(slots)
            if any((key == "NULL") != (slot > int(width or 0) or int(width or 0) < 2)
                   for slot, key in zip(slots, candidates, strict=True)):
                raise ValueError(f"Missing or unexpected slot for {claim}")
            yield witness, claim, int(games), subject, body, [
                (slot, int(width), runs, key) for slot, key in zip(slots, candidates)
                if key != "NULL"]


def rank(filename, slots, limit):
    totals, examples, frequency = Counter(), {}, Counter()
    membership, seen = defaultdict(set), set()
    for witness, claim, count, _, body, groups in rows(filename, slots):
        if (witness, claim) in seen or count < 1:
            raise ValueError(f"Ambiguous claim path or invalid occurrence count for {claim}")
        seen.add((witness, claim))
        totals[witness] += 1
        membership[witness].add(body)
        for group in groups:
            key = (witness, group)
            frequency[key] += count
            if examples.setdefault(key, body) != body:
                examples[key] = None
    if len(totals) != 2:
        raise ValueError("Require two different witnesses with implementation claims")
    shared = set.intersection(*membership.values())
    selected = {}
    for witness in sorted(totals):
        candidates = sorted((-n, g) for (w, g), n in frequency.items()
                            if w == witness and examples[w, g] is None)
        for i, (neg, group) in enumerate(candidates[:limit], 1):
            slot, width, runs, fingerprint = group
            selected[witness, group] = dict(witness=witness, rank=i, slot=slot, width=width,
                runs=runs, fixed=fingerprint, occurrences=-neg, instances=[])
    summary = {w: dict(claims=totals[w], bodies=len(membership[w])) for w in totals}
    del seen, membership, frequency, examples
    same = defaultdict(list)
    for witness, claim, count, subject, body, groups in rows(filename, slots):
        instance = dict(witness=witness, claim=claim, occurrences=count, subject=subject, body=body,
                        explore=f"/explore/entity/{subject}?lens=graph&reading=consensus")
        if body in shared:
            same[body].append(instance)
        for group in groups:
            if (witness, group) in selected:
                selected[witness, group]["instances"].append(instance)
    for g in selected.values():
        g["instances"].sort(key=lambda row: (row["body"], row["claim"]))
        g["distinct"] = len({x["body"] for x in g["instances"]})
        if g["distinct"] < 2 or sum(x["occurrences"] for x in g["instances"]) != g["occurrences"]:
            raise ValueError("Group changed between passes")
    return dict(summary=summary, shared={k: sorted(same[k], key=lambda x: x["claim"]) for k in sorted(same)},
                groups=list(selected.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--slots", type=int, nargs="+", required=True)
    parser.add_argument("--limit", type=int, default=25)
    args = parser.parse_args()
    if args.limit < 1 or min(args.slots) < 1 or len(set(args.slots)) != len(args.slots):
        parser.error("Require a positive limit and distinct positive slots in export order")
    data = rank(args.csv, args.slots, args.limit)
    args.output.write_text(json.dumps(data, indent=1) + "\n", encoding="utf8")
    print(data["summary"], len(data["shared"]), "exact bodies,", len(data["groups"]), "groups")
