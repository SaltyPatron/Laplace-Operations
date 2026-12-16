"""Summarize stored physicality tiers and inspect selected intersections via installed lpm."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import re
import shutil

from acceptance.query_surface import Native


def index(path):
    members, widths = {}, defaultdict(dict)
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            key, left, right, other, has_path, tier, width = line.rstrip("\r\n").split("|")
            flags = (left, right, other)
            if (not re.fullmatch("[0-9a-f]{32}", key) or flags.count("t") < 2
                    or set((*flags, has_path)) - {"t", "f"}):
                raise ValueError(f"Invalid intersection {key}")
            if members.setdefault(key, flags) != flags:
                raise ValueError(f"Inconsistent membership for {key}")
            if has_path == "t":
                level, size = int(tier), int(width)
                if level < 0 or size < 1 or None in widths[key]:
                    raise ValueError(f"Invalid path for {key}")
            else:
                if tier or width or widths[key]:
                    raise ValueError(f"Unexpected leaf placement for {key}")
                level, size = None, None
            if level in widths[key]:
                raise ValueError(f"Duplicate tier for {key}")
            widths[key][level] = size
    return members, widths


def check_counts(path, members, widths):
    expected = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        a, b, c, paths, leaves = line.split("|")
        group = (a, b, c)
        if group.count("t") >= 2:
            for leaf, count in [(False, int(paths)), (True, int(leaves))]:
                if count:
                    expected[group, leaf] = count
    actual = Counter((group, None in widths[key]) for key, group in members.items())
    if actual != expected:
        raise ValueError(f"Membership totals differ from aggregate: {actual} versus {expected}")


def summarize(keys, widths):
    tiers = Counter(tier for key in keys for tier in widths[key] if tier is not None)
    return dict(distinct_ids=len(keys), leaves=sum(None in widths[key] for key in keys),
                physicalities_by_tier=dict(sorted(tiers.items())),
                multiple_tiers=sum(len(widths[key]) > 1 for key in keys))


def show(native, keys, members, widths):
    def read(operation, handles):
        response = native.call("op", dict(signature=f"laplace_{operation}(blake3[])", args=[handles]))
        if response["truncated"]:
            raise ValueError(f"Incomplete {operation} result")
        return response["rows"]

    if set(keys) - members.keys():
        raise ValueError("Selection contains a handle absent from the intersections")
    placements = defaultdict(set)
    for row in read("physicalities", keys):
        placements[row["entity"]].add(row["tier"])
    parts, testimony = defaultdict(list), defaultdict(list)
    for row in read("constituents", keys):
        parts[row["entity"]].append((row["ordinal"], row["child"], row["run_length"]))
    for row in read("attested_series", keys):
        testimony[row["claim"]].append(row)
    for key in keys:
        if placements[key] != set(widths[key]) - {None}:
            raise ValueError(f"Physicality tiers changed for {key}")
        if len(parts[key]) != sum(size or 0 for size in widths[key].values()):
            raise ValueError(f"Stored width differs from the returned placements for {key}")
    ids = sorted(set(keys) | {child for key in keys for _, child, _ in parts[key]})
    labels = {row["entity"]: row["content"] for row in read("text_batch", ids)}
    return [dict(id=key, text=labels[key], tiers=sorted(placements[key]),
                 groups=[name for name, flag in zip(("first", "second", "comparison"), members[key])
                         if flag == "t"],
                 parts=[dict(ordinal=n, id=child, text=labels[child], run=run)
                        for n, child, run in sorted(parts[key])],
                 attested_series=testimony[key]) for key in keys]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path, help="psql -qAt output of witness_intersections.sql")
    parser.add_argument("--counts", type=Path, help="optional raw laplace_witness_overlap result for the same roots")
    parser.add_argument("--show", nargs="+", help="realize only these shared handles and their children via MCP")
    parser.add_argument("--lpm", default=shutil.which("lpm"))
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    members, widths = index(args.rows)
    scopes = {"first_comparison": (0, 2), "second_comparison": (1, 2),
              "either_comparison": (2,), "both_sources": (0, 1), "all_three": (0, 1, 2)}
    result = {scope: summarize([k for k, bits in members.items() if all(bits[i] == "t" for i in cols)], widths)
              for scope, cols in scopes.items()}
    if args.counts:
        check_counts(args.counts, members, widths)
        result["aggregate_matches"] = True
    if args.show:
        if not args.lpm or args.timeout <= 0:
            parser.error("MCP inspection requires lpm and a positive timeout")
        with closing(Native(args.lpm, args.timeout)) as native:
            result["selected"] = show(native, list(dict.fromkeys(args.show)), members, widths)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
