"""Recompute the ordered content roots of the locally staged Riemann sources, without loading PostgreSQL."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def manifest(data, source, *, include_pdf=True):
    if source == "openai-erh-2026":
        root = data / "OpenAI-Math/erh-2026-12-12"
        lines = (root / "verification/sources.tsv").read_text(encoding="utf-8").splitlines()
        rows = [(p, sha) for p, _, sha in (line.split("\t") for line in lines[1:])
                if p == "LICENSE" or (p.startswith(("lean/", "preprints/")) and (include_pdf or not p.endswith(".pdf")))]
        expected = 1088 + int(include_pdf)
    elif source == "alpoge-rh-2026":
        root = data / "Alpoge/rh-2026-11-20"
        lines = (root / "verification/SHA256SUMS.sources").read_text(encoding="utf-8").splitlines()
        rows = [(line[66:], line[:64]) for line in lines]
        if include_pdf:
            table = (root / "verification/sources.tsv").read_text(encoding="utf8").splitlines()
            rows.extend((p, sha) for p, _, sha in (line.split("\t") for line in table[1:]) if p == "remark.pdf")
        expected = 175190 + int(include_pdf)
    else:
        raise ValueError(source)
    paths = dict(sorted(rows, key=lambda pair: pair[0].encode("utf-8")))
    if len(paths) != expected or len(rows) != expected:
        raise ValueError(f"Unexpected manifest size {len(rows)} or duplicate paths")
    return root, paths


def verify_inputs(root, paths, jobs):
    # Independent publisher digests cover the original bytes, not Merkle IDs.
    def check(path):
        with (root / path).open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != paths[path]:
            raise ValueError(f"Source checksum mismatch for {path}")

    entries = list(paths)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for start in range(0, len(entries), 4096):
            group = entries[start:start + 4096]
            list(pool.map(check, group))


def check_readings(root, source, relations):
    # Edition checks against the source bytes. They never supply input, claims
    # or identities to the reader. The release manifests bind these controls.
    required = {"imported module", "declared identifier", "declaration signature",
                "implemented by", "declared namespace", "ends scope", "resolved revision"}
    missing = sorted(key for key in required if not relations[key])
    if missing or relations["referenced identifier"]:
        raise ValueError(f"Missing roles {missing} or independent lexical identifier testimony")
    if source != "openai-erh-2026":
        return
    paper, = root.glob("preprints/*/build/main.tex")
    text = paper.read_text(encoding="utf8")
    # Counts here are placements, not distinct claims. Multiple identical
    # references may be carried by one attestation with a larger token count.
    controls = {
        "defines label": text.count(r"\label{"),
        "references label": len(re.findall(r"\\(?:auto|eq|c|C|page)?ref\{", text)),
        "cites": sum(item.count(",") + 1 for item in re.findall(r"\\cite(?:\[[^]]+\])?\{([^}]+)\}", text)),
        "environment name": text.count(r"\begin{") + text.count(r"\newtheorem{"),
        "theorem title": text.count(r"\newtheorem{"),
    }
    for role, expected in controls.items():
        if not expected or relations[role] != expected:
            raise ValueError(f"Expected {expected} {role} placements, received {relations[role]}")
    for role in ("environment options", "macro expansion", "theorem counter", "formula",
                 "declared section", "bibliography key", "contains sorry placeholder"):
        if not relations[role]:
            raise ValueError(f"Missing {role} in {source}")


def read_source(args, root, paths):
    if args.read_log:
        return args.read_log.read_text(encoding="utf8")
    command = [args.engine]
    if args.config:
        command.extend(["--config", args.config])
    env = dict(os.environ, LAPLACE_DATA=str(args.root.resolve()))
    if args.expect_grammars or args.expect_recipes:
        where = subprocess.run([*command, "--where"], check=True, stdout=subprocess.PIPE,
                               encoding="utf8", env=env)
        resolved = json.loads(where.stdout)["resolved"]
        for name, expected in (("grammars", args.expect_grammars), ("recipes", args.expect_recipes)):
            if expected and not expected.samefile(resolved[name]):
                raise ValueError(f"Expected {name} at {expected}, engine selected {resolved[name]}")

    # Let the ordinary source declaration select inputs. One invocation owns
    # source order and continuations. --batch-mb bounds independent file batches.
    command.extend(["ingest", "--one", "--no-load", "--trunks", "-j", str(args.jobs),
                    "--batch-mb", str(args.batch_mib)])
    if args.legacy_without_pdf:
        command.extend(["-s", args.source, root / "lean"])
        command.extend(root / p for p in paths if not p.startswith("lean/"))
    else:
        command.append(args.source)
    run = subprocess.run(command, encoding="utf-8", capture_output=True, env=env)
    if run.returncode:
        raise RuntimeError(f"Failed at {args.source}\n{run.stdout[-700:]}\n{run.stderr[-700:]}")
    return run.stdout + "\n" + run.stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("openai-erh-2026", "alpoge-rh-2026"))
    parser.add_argument("--root", type=Path, default=os.environ.get("LAPLACE_DATA"))
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--expect-grammars", type=Path)
    parser.add_argument("--expect-recipes", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--read-log", type=Path, help="Check a completed --trunks log against all original source checksums")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--batch-mib", type=int, default=6)
    parser.add_argument("--legacy-without-pdf", action="store_true", help="Use the earlier source inventory that omitted PDF inputs")
    args = parser.parse_args()
    if not args.root or args.batch_mib < 1 or args.jobs < 1:
        parser.error("supply --root, positive --jobs and positive --batch-mib")
    root, paths = manifest(args.root.resolve(), args.source, include_pdf=not args.legacy_without_pdf)
    if args.read_log and (args.config or args.expect_grammars or args.expect_recipes):
        parser.error("an existing log cannot establish the engine's current configuration")
    output = read_source(args, root, paths)
    verify_inputs(root, paths, args.jobs)
    roots = {}
    relations = Counter()
    counts = re.findall(r"([\d,]+) claims said by records", output)
    mismatches = re.findall(r"^== decomposition: .*?mismatched (\d+)\b", output, re.M)
    omissions = re.findall(r"^== unresolved obligations: ([\d,]+) ", output, re.M)
    if len(counts) != 1 or mismatches != ["0"] or omissions != ["0"]:
        raise RuntimeError(f"Incomplete reading for {args.source}, claims {counts}, "
                           f"mismatches {mismatches}, unresolved {omissions}")
    observations = int(counts[0].replace(",", ""))
    for relation, count in re.findall(r'^[ \t]+\S+[ \t]+relation "([^"]+)"[^\n]*?[ \t]+([\d,]+)$', output, re.M):
        relations[relation] += int(count.replace(",", ""))
    for digest, file in re.findall(r"^  trunk ([a-f0-9]{32})  (.*)$", output, re.M):
        path = Path(file).relative_to(root).as_posix()
        if path not in paths or path in roots:
            raise ValueError(f"Unexpected or repeated input {path}")
        roots[path] = digest
    if roots.keys() != paths.keys():
        raise ValueError(f"Missing inputs {sorted(paths.keys() - roots.keys())[:5]}")
    if not args.legacy_without_pdf:
        check_readings(root, args.source, relations)
    result = dict(source=args.source, observations=observations, relations=relations,
                  files=[[p, paths[p], roots[p]] for p in paths])
    args.output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(f"{len(roots)} files, {observations} observations")


if __name__ == "__main__":
    main()
