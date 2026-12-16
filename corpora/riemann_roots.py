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


def batches(root, paths, budget, jobs):
    # A no-load process retains every composition. Bound each invocation, never
    # split an input file, and group complete subdirectories on long Windows paths.
    sizes = Counter()
    children = {}
    def check(path):
        f = root / path
        payload = f.read_bytes()
        if hashlib.sha256(payload).hexdigest() != paths[path]:
            raise ValueError(f"Source checksum mismatch for {path}")
        return f, len(payload)

    entries = list(paths)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for start in range(0, len(entries), 4096):
            group = entries[start:start + 4096]
            for f, size in pool.map(check, group):
                while f != root:
                    sizes[f] += size
                    children.setdefault(f.parent, set()).add(f)
                    f = f.parent
            print(f"{start + len(group)}/{len(entries)} file checksums verified", flush=True)

    def units(directory):
        for item in sorted(children[directory]):
            if item in children and sizes[item] > budget:
                yield from units(item)
            else:
                yield item

    batch, size, chars = [], 0, 0
    for item in units(root):
        cost = len(str(item).encode("utf-16-le")) // 2 + 3
        if batch and (size + sizes[item] > budget or chars + cost > 29000):
            yield batch
            batch, size, chars = [], 0, 0
        batch.append(str(item))
        size += sizes[item]
        chars += cost
    if batch:
        yield batch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("openai-erh-2026", "alpoge-rh-2026"))
    parser.add_argument("--root", type=Path, default=os.environ.get("LAPLACE_DATA"))
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--read-log", type=Path, help="Check a completed --trunks log against all original source checksums")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--batch-mib", type=int, default=6)
    parser.add_argument("--legacy-without-pdf", action="store_true", help="Use the earlier source inventory that omitted PDF inputs")
    args = parser.parse_args()
    if not args.root or args.batch_mib < 1 or args.jobs < 1:
        parser.error("supply --root, positive --jobs and positive --batch-mib")
    root, paths = manifest(args.root.resolve(), args.source, include_pdf=not args.legacy_without_pdf)
    command = [args.engine]
    if args.config:
        command.extend(["--config", args.config])
    command.extend(["ingest", "--no-load", "--trunks", "-j", str(args.jobs), "-s", args.source])
    roots = {}
    relations = Counter()
    observations = 0
    def readings():
        groups = batches(root, paths, args.batch_mib << 20, args.jobs)
        if args.read_log:
            # Consume the generator to verify every source hash even when
            # reusing an existing native --trunks run.
            for _ in groups:
                pass
            yield args.read_log, args.read_log.read_text(encoding="utf8")
            return
        for group in groups:
            run = subprocess.run([*command, *group], encoding="utf-8", capture_output=True)
            if run.returncode:
                raise RuntimeError(f"Failed at {group[0]}\n{run.stdout[-700:]}\n{run.stderr[-700:]}")
            yield group[0], run.stdout + "\n" + run.stderr

    for origin, output in readings():
        counts = re.search(r"([\d,]+) claims said by records", output)
        if (not counts or "mismatched 0" not in output
                or "unresolved obligations: 0 " not in output):
            raise RuntimeError(f"Failed at {origin}\n{output[-700:]}")
        observations += int(counts[1].replace(",", ""))
        for relation, count in re.findall(r'^[ \t]+\S+[ \t]+relation "([^"]+)"[^\n]*?[ \t]+([\d,]+)$', output, re.M):
            relations[relation] += int(count.replace(",", ""))
        for digest, file in re.findall(r"^  trunk ([a-f0-9]{32})  (.*)$", output, re.M):
            path = Path(file).relative_to(root).as_posix()
            if path not in paths or path in roots:
                raise ValueError(f"Unexpected or repeated input {path}")
            roots[path] = digest
        print(f"{len(roots)}/{len(paths)} files, {observations} observations", flush=True)
    if roots.keys() != paths.keys():
        raise ValueError(f"Missing inputs {sorted(paths.keys() - roots.keys())[:5]}")
    result = dict(source=args.source, observations=observations, relations=relations,
                  files=[[p, paths[p], roots[p]] for p in paths])
    args.output.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
