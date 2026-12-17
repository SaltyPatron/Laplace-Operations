"""Verify original comment spans against plain UAX #29 handles under each native content root."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from riemann_roots import manifest
from verify_project_readings import native


# Only read Tree-sitter's named node ranges. The grammar decides what is
# comment text, including escapes, nested comments and string exclusions.
NODE = re.compile(rb"\((source_file|line_comment|comment_text|comment) \[(\d+), (\d+)\] - \[(\d+), (\d+)\]")


def spans(cli, grammars, language, paths, work):
    lib, = (p for p in grammars.glob(f"*tree-sitter-{language}.*") if p.suffix in (".dll", ".so", ".dylib"))
    inputs = work / "paths"
    inputs.write_text("".join(str(p) + "\n" for p in paths), encoding="utf8")
    tree = subprocess.run([cli, "parse", "--lib-path", lib, "--lang-name", language, "--paths", inputs],
                          stdout=subprocess.PIPE, check=True).stdout
    current = -1
    by_file = defaultdict(list)
    for node, a, b, c, d in NODE.findall(tree):
        start, column, stop, end = map(int, (a, b, c, d))
        if node == b"source_file":
            current += 1
            path = paths[current]
            data = path.read_bytes()
            offsets = [0] + [m.end() for m in re.finditer(b"\n", data)]
            if offsets[stop] + end != len(data):
                raise ValueError(f"Unexpected root extent for {path}")
            continue
        if node == b"line_comment":
            if start != stop:
                raise ValueError(f"Line comment consumes another line in {path}:{start+1}")
            continue
        value = data[offsets[start]+column:offsets[stop]+end].strip()
        if value:
            by_file[path].append((start + 1, value))
    if current + 1 != len(paths):
        raise ValueError("Incomplete syntax inventory")
    return by_file


def descendants(root, paths):
    pending, seen = [root], set()
    while pending:
        handle = pending.pop()
        if handle not in seen:
            seen.add(handle)
            pending.extend(paths.get(handle, ()))
    return seen


def native_groups(args, command, source, paths):
    if args.capture:
        # Reuse the native exports already collected for formula checks. Each
        # covered input must still agree with its pinned content root.
        from verify_comment_formulas import read_paths
        remaining = set(paths)
        for export, log in args.capture:
            roots = {}
            for key, name in re.findall(r"^  trunk ([0-9a-f]{32})  (.+)$", log.read_text(encoding="utf8"), re.M):
                file = Path(name).resolve()
                if file in roots:
                    raise ValueError(f"Repeated root for {file}")
                roots[file] = key
            group = sorted(remaining.intersection(roots))
            if group:
                edges = {parent: [child for child, _ in parts] for parent, parts in read_paths(export).items()}
                yield group, roots, edges
                remaining.difference_update(group)
        if remaining:
            raise ValueError(f"Missing exports for {len(remaining)} comment-bearing files")
        return
    for i in range(0, len(paths), 80):
        group = paths[i:i+80]
        roots, output, _ = native(command, "--entities", "-s", source, *group)
        edges = {}
        for row in output.splitlines():
            if row.startswith("path\t"):
                _, parent, tier, *parts = row.split("\t")
                edges[parent] = [part.split("*")[0] for part in parts]
        yield group, roots, edges


def verify(args):
    command = [args.engine] + (["--config", args.config] if args.config else [])
    readings = json.loads(args.readings.read_text(encoding="utf8"))
    source = readings["source"]
    root, files = manifest(args.data.resolve(), source)
    expected = {root / p: h for p, _, h in readings["files"]}
    counts, controls = Counter(), {}
    results, failures = [], []
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        plain = work / "plain"
        plain.mkdir()
        comments = {}
        for extension, language in ((".lean", "lean_laplace"), (".tex", "latex")):
            paths = []
            for name, checksum in files.items():
                if not name.endswith(extension):
                    continue
                path = root / name
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != checksum:
                    raise ValueError(f"Checksum mismatch for {path}")
                counts[extension] += 1
                if extension == ".tex" or b"/-" in data or b"--" in data:
                    paths.append(path)
            for i in range(0, len(paths), 100):
                comments.update(spans(args.tree_sitter, args.grammars, language, paths[i:i+100], work))
        for values in comments.values():
            for line, value in values:
                if value not in controls:
                    path = plain / f"{len(controls)}.txt"
                    path.write_bytes(value)
                    controls[value] = path
        if not controls:
            return dict(inputs=counts, files=0, distinct=0, occurrences=0, results=[])
        ids, _, _ = native(command, plain)
        for group, roots, edges in native_groups(args, command, source, list(comments)):
            for file in group:
                if roots[file] != expected[file]:
                    raise ValueError(f"Batch changed the content root for {file}")
                reached = descendants(roots[file], edges)
                spans_seen = []
                for line, value in comments[file]:
                    label = ids[controls[value]]
                    if label not in reached:
                        failures.append((str(file), line, label, value[:90]))
                    spans_seen.append((line, label))
                results.append(dict(file=file.relative_to(root).as_posix(), root=roots[file], spans=spans_seen))
    if failures:
        raise ValueError(f"{len(failures)} unmatched spans out of {sum(len(x) for x in comments.values())}: {failures[:4]}")
    return dict(inputs=counts, files=len(comments), distinct=len(controls),
                occurrences=sum(len(v) for v in comments.values()), results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree-sitter", default="tree-sitter")
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--capture", nargs=2, type=Path, action="append", metavar=("PATHS", "TRUNKS"))
    for key in ("data", "grammars", "readings", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    result = verify(args)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print({k: v for k, v in result.items() if k != "results"})
