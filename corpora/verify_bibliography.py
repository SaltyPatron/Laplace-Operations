"""Walk citation, bibliography, hyperlink and source handles before admission."""
from collections import defaultdict
from pathlib import Path
import argparse
import csv
import hashlib
import json
import subprocess
from tempfile import TemporaryDirectory

from verify_project_readings import native


def reachable(graph, root):
    pending, seen = [root], set()
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(graph.get(node, ()))
    return seen


def verify(engine, config, data, destination):
    command = [engine] + (["--config", config] if config else [])
    november = data / "Alpoge/rh-2026-11-20"
    with (november / "verification/sources.tsv").open(encoding="utf8") as stream:
        note, = [r for r in csv.DictReader(stream, delimiter="\t") if r["file"] == "remark.pdf"]
    document = november / note["file"]
    if hashlib.sha256(document.read_bytes()).hexdigest() != note["sha256"]:
        raise ValueError("Staged PDF differs from the cited source manifest")
    pdf, _, _ = native(command, "-s", "alpoge-rh-2026", document)
    manuscript, = (data / "OpenAI-Math/erh-2026-12-12/preprints").rglob("main.tex")
    labels = ["cites", "bibliography key", "link destination", "defines label", "references label",
              "Alpoge", note["url"]]
    with TemporaryDirectory() as tmp:
        controls = {Path(tmp) / f"{i}.txt": name for i, name in enumerate(labels)}
        for path, name in controls.items():
            path.write_bytes(name.encode("utf8"))
        roots, _, _ = native(command, tmp)
        ids = {name: roots[path] for path, name in controls.items()}

    # Only path evidence is required, no label realization of the manuscript.
    graph = {}
    with TemporaryDirectory() as tmp:
        log = Path(tmp) / "roots"
        with log.open("wb") as err, subprocess.Popen(
                [*command, "ingest", "--no-load", "--trunks", "--entities", "-j", "4",
                 "-s", "openai-erh-2026", manuscript], stdout=subprocess.PIPE, stderr=err) as proc:
            for row in proc.stdout:
                if row.startswith(b"path\t"):
                    _, parent, _, *children = row.rstrip().decode("ascii").split("\t")
                    graph[parent] = tuple(k for value in children for k, n in [value.split("*")] for _ in range(int(n)))
            if proc.wait():
                raise ValueError(log.read_text(encoding="utf8")[-1000:])
        lines = log.read_text(encoding="utf8").splitlines()
        root, = [line.split()[1] for line in lines if line.startswith("  trunk ")]
    roles = defaultdict(lambda: defaultdict(list))
    predicates = {ids[label]: label for label in labels[:5]}
    for claim in reachable(graph, root):
        parts = graph.get(claim, ())
        if len(parts) == 3 and parts[1] in predicates:
            roles[predicates[parts[1]]][parts[2]].append((claim, parts[0]))
    for references, definitions in (("cites", "bibliography key"), ("references label", "defines label")):
        if not roles[references] or roles[references].keys() - roles[definitions].keys():
            raise ValueError(f"Unmatched {references}")
        if any(len(defs) != 1 for defs in roles[definitions].values()):
            raise ValueError(f"Ambiguous {definitions}")
    key = ids["Alpoge"]
    url = ids[note["url"]]
    definition, item = roles["bibliography key"][key][0]
    citation = roles["cites"][key]
    links = roles["link destination"][url]
    if not citation or not links or url not in reachable(graph, item):
        raise ValueError("The cited bibliography item does not contain the source URL")
    others = [k for k, entries in roles["bibliography key"].items()
              if k != key and any(url in reachable(graph, s) for _, s in entries)]
    result = dict(manuscript=root, distinct={role: len(values) for role, values in roles.items()},
                  key=key, citations=citation, definition=definition, item=item,
                  links=links, url=url, other_entries_with_same_url=others,
                  source_manifest=note, pdf_text=pdf[document])
    destination.write_text(json.dumps(result, indent=2), encoding="utf8")
    print(result["distinct"], "cited URL", url, "entry", item, "other entries with this URL", len(others))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    verify(args.engine, args.config, args.data.resolve(), args.output)
