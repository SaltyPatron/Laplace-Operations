"""Compare file-scoped, witnessed Lean declarations. A shared spelling only nominates pairs."""
import argparse
from collections import defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil

from acceptance.query_surface import Native


def locations(readings, verification, export, files):
    report = json.loads(verification.read_bytes())
    inventory = json.loads(readings.read_bytes())
    if (report["source"] != inventory["source"] or report["files"] != len(inventory["files"])
            or report["source_check"]["files"] != report["modules"]):
        raise ValueError("Require a verified module inventory")
    selected, wanted = {}, set()
    claims = defaultdict(list)
    with export.open(encoding="utf8") as stream:
        if next(stream).strip().split("|") != ["source", report["database"], report["witness"], report["collection"]]:
            raise ValueError("Import export is for a different reading")
        for line in stream:
            kind, *parts = line.rstrip("\n").split("|")
            if kind == "file":
                at, run, file_id, body = parts
                for i in range(int(at)-1, int(at)-1+int(run)):
                    path, sha256, expected = inventory["files"][i]
                    if path in files:
                        if body != expected or path in selected:
                            raise ValueError(f"Unexpected file placement {path}")
                        wanted.add(body)
                        selected[path] = dict(file=file_id, body=body, ordinal=i+1, sha256=sha256)
            elif kind == "place":
                body, path, run, claim = parts
                if body in wanted:
                    claims[body].append((path, int(run), claim))
    if set(selected) != set(files) or not all(v["body"] in claims for v in selected.values()):
        raise ValueError("Missing file or placements")
    return report["witness"], selected, claims


def outline(client, entry, placements, triples, labels):
    """Check the reader against the original digest and ordered substrate placements."""
    relations = ["imported module", "declared namespace", "declares constructor",
                 "declaration signature", "contains sorry placeholder"]
    result = client.call("file_outline", dict(file=entry["file"], include_text=True, relations=relations))
    if result.get("truncated") or len(result["files"]) != 1:
        raise ValueError(f"Expected a complete file outline for {entry['file']}")
    file = result["files"][0]
    source = file["text"].encode("utf8")
    if (file["file"] != entry["file"] or len(source) != file["bytes"]
            or hashlib.sha256(source).hexdigest() != entry["sha256"]):
        raise ValueError(f"Original source differs at {entry['file']}")
    expected, declarations = [], []
    for path, run, claim in sorted(placements, key=lambda row: tuple(map(int, row[0].split(".")))):
        subject, predicate, value = triples[claim]
        if labels[predicate] in relations:
            expected.extend([(claim, subject, predicate, value, labels[predicate])] * run)
        elif labels[predicate] == "declared identifier":
            declarations.extend([(claim, subject)] * run)
    actual = [(r["claim"], r["subject"], r["predicate"], r["object"], r["relation"])
              for r in file["readings"]]
    if actual != expected or declarations != [(d["claim"], d["subject"]) for d in file["declarations"]]:
        raise ValueError(f"Outline disagrees with occurrence order at {entry['file']}")
    locations = defaultdict(list)
    for decl in file["declarations"]:
        start, end = decl["byte_start"], decl["byte_end"]
        if not (0 <= start < end <= len(source) and decl["name"].encode() in source[start:end]
                and source.count(b"\n", 0, start) < decl["line"] <= source.count(b"\n", 0, end)+1):
            raise ValueError(f"Declaration outside source at {decl['claim']}")
        locations[decl["subject"]].append({k: decl[k] for k in ("syntax", "line", "byte_start", "byte_end")})
    entry.update(bytes=len(source), readings=file["readings"])
    return locations


def compare(client, witness, selected, claims, left, right):
    def read(name, ids):
        ids = sorted(set(ids))
        for start in range(0, len(ids), 128):
            response = client.call("op", dict(signature=f"laplace_{name}(blake3[])",
                                               args=[ids[start:start+128]], max_rows=1024))
            if response.get("truncated"):
                raise ValueError(f"Truncated {name}")
            yield from response["rows"]

    ids = {claim for group in claims.values() for _, _, claim in group}
    triples = defaultdict(list)
    for vertex in read("constituents", ids):
        triples[vertex["entity"]].append((vertex["ordinal"], vertex["run_length"], vertex["child"]))
    testimony = {r["claim"]: r for r in read("attested_series", ids)
                 if r["trunk"] == witness and r["witness"] and r["games"] > 0}
    standings = {r["claim"]: r for r in read("standings", ids) if r["matches"] > 0}
    if ids != testimony.keys() or ids != standings.keys() or triples.keys() != ids:
        raise ValueError("Missing testimony, consensus or path for selected occurrences")
    ordered = {}
    for claim, parts in triples.items():
        if sorted((n, run) for n, run, _ in parts) != [(1, 1), (2, 1), (3, 1)]:
            raise ValueError(f"Unexpected claim structure for {claim}")
        ordered[claim] = [v for _, _, v in sorted(parts)]
    labels = {r["entity"]: r["content"] for r in read("text_batch", (p for _, p, _ in ordered.values()))}
    names = defaultdict(list)
    for file, entry in selected.items():
        positions = outline(client, entry, claims[entry["body"]], ordered, labels)
        subjects = defaultdict(dict)
        for path, run, claim in claims[entry["body"]]:
            subject, predicate, value = ordered[claim]
            role = labels[predicate]
            if role not in ("declared identifier", "declaration signature", "implemented by", "contains sorry placeholder"):
                continue
            prop = subjects[subject].setdefault(role, dict(value=value, claim=claim, placements=[]))
            if prop["claim"] != claim:
                raise ValueError(f"Ambiguous {role} on {subject}")
            prop["placements"].append(dict(path=path, run=run))
        for subject, roles in subjects.items():
            if "declared identifier" in roles:
                names[roles["declared identifier"]["value"]].append(dict(
                    path=file, subject=subject, locations=positions[subject], roles=roles))

    matches = {key:items for key, items in names.items()
               if any(i["path"] in left for i in items) and any(i["path"] in right for i in items)}
    names_text = {r["entity"]: r["content"] for r in read("text_batch", matches)}
    pairs = []
    for key, items in sorted(matches.items()):
        for a in (i for i in items if i["path"] in left):
            for b in (i for i in items if i["path"] in right):
                def equal(role):
                    if role not in a["roles"] or role not in b["roles"]:
                        return None
                    return a["roles"][role]["value"] == b["roles"][role]["value"]
                pairs.append(dict(name=names_text[key], name_id=key, same_signature=equal("declaration signature"),
                                  same_body=equal("implemented by"), left=a, right=b))
    evidence = {claim: dict(parts=ordered[claim], series=testimony[claim], consensus=standings[claim])
                for claim in sorted(ids)}
    return dict(witness=witness, files=selected, verified_claims=len(ids), pairs=pairs, evidence=evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("readings", "verification", "export", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--left", nargs="+", required=True)
    parser.add_argument("--right", nargs="+", required=True)
    parser.add_argument("--lpm", default=shutil.which("lpm"))
    args = parser.parse_args()
    if set(args.left).intersection(args.right):
        parser.error("File sets must be disjoint")
    data = locations(args.readings, args.verification, args.export, set(args.left+args.right))
    with closing(Native(args.lpm, 120)) as client:
        result = compare(client, *data, args.left, args.right)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    for pair in result["pairs"]:
        print(pair["name"], "same signature", pair["same_signature"], "same body", pair["same_body"])


if __name__ == "__main__":
    main()
