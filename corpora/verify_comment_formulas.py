"""Join actual --entities --trunks content paths to a published formula export."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import shutil

from acceptance.query_surface import Native


def read_paths(path):
    edges = {}
    with path.open(encoding="utf8") as stream:
        for line in stream:
            if not line.startswith("path\t"):
                continue
            _, parent, tier, *items = line.rstrip("\r\n").split("\t")
            if not re.fullmatch("[0-9a-f]{32}", parent) or int(tier) <= 0:
                raise ValueError(f"Invalid path {parent}")
            vertices = []
            for item in items:
                child, run = item.split("*")
                if not re.fullmatch("[0-9a-f]{32}", child) or int(run) <= 0:
                    raise ValueError(f"Invalid vertex in {parent}")
                vertices.append((child, int(run)))
            if edges.setdefault(parent, vertices) != vertices:
                raise ValueError(f"Conflicting paths for {parent}")
    return edges


def collect(roots, edges, predicate):
    for line in roots.read_text(encoding="utf8").splitlines():
        match = re.fullmatch(r"  trunk ([0-9a-f]{32})  (.+)", line)
        if not match:
            continue
        root, source = match.groups()
        if root not in edges:
            raise ValueError(f"No content path for {source}")
        # Multiplicity belongs to the walk from this file, not to the number
        # of unique handles in the batch or the number of rendered labels.
        pending = [(root, 1)]
        occurrences = Counter()
        while pending:
            parent, count = pending.pop()
            path = edges.get(parent, ())
            if len(path) == 3 and path[1] == (predicate, 1) and all(run == 1 for _, run in path):
                occurrences[parent, path[0][0], path[2][0]] += count
            else:
                pending.extend((child, count * run) for child, run in path if child in edges)
        yield dict(file=source, root=root, formulas=[
            dict(claim=c, subject=s, expression=e, uses=n)
            for (c, s, e), n in sorted(occurrences.items())])


def compare(client, args):
    def probe(signature, values):
        reply = client.call("op", dict(signature=signature, args=[values], max_rows=1024))
        if reply.get("truncated"):
            raise ValueError(f"Incomplete {signature} response")
        return reply["rows"]

    predicate, = probe("laplace_text_id(text)", "formula")
    predicate = predicate["value"]
    files = list(collect(args.roots, read_paths(args.paths), predicate))
    counts = Counter()
    for file in files:
        for row in file["formulas"]:
            counts[row["expression"]] += row["uses"]
    if not counts:
        raise ValueError("No reachable formula readings")
    # Input is the three-column output of verify_math.CLAIMS. Verify the
    # witness and exact ordered relation for every proposed shared handle.
    expected = {}
    for line in args.export.read_text(encoding="utf-8-sig").splitlines():
        claim, tokens, expression = line.split("|")
        if claim in expected:
            raise ValueError(f"Duplicate published claim {claim}")
        expected[claim] = expression, int(tokens)
    manuscript, = collect(args.paper_roots, read_paths(args.paper_paths), predicate)
    document = Path(manuscript["file"])
    if document.suffix != ".tex" or any(Path(f["file"]).suffix != ".lean" for f in files):
        raise ValueError("Require separate LaTeX and Lean readings")
    roots = json.loads(args.readings.read_text(encoding="utf8"))
    root = args.root.resolve()
    saved = {name: (sha, key) for name, sha, key in roots["files"]}
    observed_files = set()
    for f in [manuscript, *files]:
        path = Path(f["file"]).resolve()
        name = path.relative_to(root).as_posix()
        if name in observed_files or saved.get(name) != (hashlib.sha256(path.read_bytes()).hexdigest(), f["root"]):
            raise ValueError(f"Stale or repeated root for {name}")
        observed_files.add(name)
    written, notes = Counter(), Counter()
    for f in [manuscript, *files]:
        bucket = written if f is manuscript else notes
        for span in f["formulas"]:
            bucket[span["claim"], span["expression"]] += span["uses"]
    recorded = Counter({(claim, expr): n for claim, (expr, n) in expected.items()})
    if written + notes != recorded:
        raise ValueError("Formula testimony does not match the disjoint file readings")
    # A Lean span cannot be its own evidence for a manuscript occurrence.
    expected = {claim: (expr, n) for (claim, expr), n in written.items() if expr in counts}
    links = defaultdict(list)
    keys = sorted(expected)
    for start in range(0, len(keys), 128):
        batch = keys[start:start + 128]
        parts = defaultdict(dict)
        for row in probe("laplace_constituents(blake3[])", batch):
            parts[row["entity"]][row["ordinal"]] = row["child"]
        series = {r["claim"]: r for r in probe("laplace_attested_series(blake3[])", batch)
                  if r["trunk"] == args.witness and r["witness"]}
        for claim in batch:
            expr, tokens = expected[claim]
            if (set(parts[claim]) != {1, 2, 3} or parts[claim][2] != predicate
                    or parts[claim][3] != expr or series.get(claim, {}).get("tokens") != recorded[claim, expr]):
                raise ValueError(f"Unsupported published link {claim}")
            links[expr].append(dict(claim=claim, subject=parts[claim][1], tokens=tokens, witness_tokens=recorded[claim, expr]))
    labels = {r["entity"]: r["content"] for r in probe("laplace_text_batch(blake3[])", sorted(links))} if links else {}
    summary = dict(manuscript_root=manuscript["root"], paper_occurrences=written.total(),
                   comment_claims=len(notes), paper_claims=len(written), files=len(files), occurrences=sum(counts.values()), distinct=len(counts),
                   shared=len(links), shared_occurrences=sum(counts[k] for k in links),
                   published_claims=len(expected))
    return dict(summary=summary, witness=args.witness, files=files,
                shared=[dict(expression=k, notation=labels[k], uses=counts[k], published=links[k])
                        for k in sorted(links)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("paths", "roots", "export", "output", "paper-paths", "paper-roots", "readings", "root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--witness", required=True)
    parser.add_argument("--lpm", default=shutil.which("lpm"))
    args = parser.parse_args()
    with closing(Native(args.lpm, 120)) as client:
        report = compare(client, args)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
