"""Reconcile witnessed Lean imports to ordered file records and local module paths.

The target is the module's declared path. Only the Lean elaborator can tell
whether a declaration actually uses a theorem from one of its imports.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path, PurePosixPath
import tomllib

from riemann_roots import manifest


def modules(root, files):
    source = PurePosixPath("lean")
    config = root / source / "lakefile.toml"
    if config.exists():
        source /= tomllib.loads(config.read_text(encoding="utf8")).get("srcDir", "")
    result = {}
    for name in files:
        if not name.endswith(".lean"):
            continue
        module = ".".join(PurePosixPath(name).relative_to(source).with_suffix("").parts)
        if module in result:
            raise ValueError(f"Ambiguous module path {module}")
        result[module] = name
    index = root / "verification/erh.modules"
    if index.exists() and set(index.read_text(encoding="utf8").splitlines()) != result.keys():
        raise ValueError("Module paths disagree with the supplied module list")
    return result


def check_sources(root, paths, files, places, targets):
    """Check the exact header lines of these two editions against ordered roles.

    This is an independent source control. It does not discover module names,
    rewrite the input, or contribute records to ingestion. Reject a different
    layout instead of silently assuming the same coverage on another edition.
    """
    prefixes = tuple((qualifier + "import " + scope).encode("ascii")
                     for qualifier in ("", "public ", "meta ", "public meta ")
                     for scope in ("", "all "))
    checked = 0
    locations = 0

    def read(pair):
        path, body = pair
        data = (root / path).read_bytes()
        if hashlib.sha256(data).hexdigest() != paths[path]:
            raise ValueError(f"Source checksum differs for {path}")
        lines = [line for line in data.splitlines() if line.startswith(prefixes)]
        expected = []
        previous = ()
        for ordinal, run, claim in sorted(places.get(body, ())):
            if ordinal <= previous or min(ordinal) < 1 or run <= 0:
                raise ValueError(f"Invalid import position {ordinal} in {path}")
            previous = ordinal
            expected.extend([targets[claim][1].encode("utf8")] * run)
        if len(lines) != len(expected):
            raise ValueError(f"{path} has {len(lines)} import lines, {len(expected)} placements")
        for number, (line, name) in enumerate(zip(lines, expected), start=1):
            if not any(line == prefix + name for prefix in prefixes):
                raise ValueError(f"{path} import {number} differs: {line!r}, expected {name!r}")
        return len(expected)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for start in range(0, len(files), 4096):
            group = ((p, body) for p, _, body in files[start:start + 4096] if p.endswith(".lean"))
            for count in pool.map(read, group):
                checked += 1
                locations += count
    return dict(files=checked, ordered_imports=locations)


def import_cone(entry, local, content, places, targets):
    """Walk verified file placements. Stop at imports absent from the manifest."""
    if entry not in local:
        raise ValueError(f"Unknown entry module {entry}")
    visited, outside, claims = set(), set(), set()
    direct = []
    pending = [entry]
    occurrences = 0
    while pending:
        module = pending.pop()
        if module in visited:
            continue
        visited.add(module)
        file = local[module]
        for path, count, claim in sorted(places[content[file]]):
            target, name = targets[claim]
            claims.add(claim)
            occurrences += count
            if module == entry:
                direct.append(dict(path=path, run=count, claim=claim, module=name,
                                   module_id=target, file=local.get(name)))
            if name in local:
                pending.append(name)
            else:
                outside.add(name)
    return dict(entry=entry, file=local[entry], direct=direct, local_including_entry=len(visited),
                local_unreached=len(local)-len(visited), outside_cone=sorted(local.keys()-visited),
                import_placements=occurrences,
                distinct_claims=len(claims), outside=sorted(outside))


def verify(data, readings, export, entries=()):
    original = json.loads(readings.read_text(encoding="utf8"))
    source = original["source"]
    root, paths = manifest(data, source, include_pdf=any(row[0].endswith(".pdf") for row in original["files"]))
    files = original["files"]
    if [(p, h) for p, h, _ in files] != list(paths.items()):
        raise ValueError("Export input order or source checksum differs from manifest")
    local = modules(root, paths)
    owners, places = defaultdict(list), defaultdict(list)
    expected, observed = Counter(), Counter()
    targets, examples, roles = {}, {}, defaultdict(set)
    coverage, origins, referenced = Counter(), set(), set()
    count = 0

    def account(body, ordinal, length, claim):
        places[body].append((ordinal, length, claim))
        target_id, name = targets[claim]
        kind = "local" if name in local else "outside_manifest"
        for file, fid in owners[body]:
            observed[claim] += length
            origins.add(file)
            referenced.add(name)
            coverage[kind] += length
            examples.setdefault(kind, dict(file=file, file_id=fid, body=body, ordinal=ordinal[0], path=ordinal,
                                            claim=claim, module=name, module_id=target_id,
                                            target=local.get(name)))

    with export.open(encoding="utf8") as stream:
        tag, database, witness, collection = next(stream).rstrip().split("|")
        if tag != "source" or not witness or not collection:
            raise ValueError("Missing source identity")
        for row in stream:
            tag, *parts = row.rstrip("\n").split("|")
            if tag == "file":
                ordinal, length, fid, body = parts
                if int(ordinal) != count + 1:
                    raise ValueError(f"Unexpected file ordinal {ordinal}")
                for _ in range(int(length)):
                    file, _, content = files[count]
                    if file.endswith(".lean"):
                        if content != body:
                            raise ValueError(f"Unexpected content for {file} at {ordinal}: {content} vs {body}")
                        owners[body].append((file, fid))
                    count += 1
            elif tag == "import":
                claim, games, tokens, target_id, name, record = parts
                if not name or not target_id or int(games) != int(tokens):
                    raise ValueError(f"Incomplete or non-unit import {claim}")
                if claim in targets and (targets[claim] != (target_id, name) or expected[claim] != int(tokens)):
                    raise ValueError(f"Ambiguous target for {claim}")
                expected[claim] = int(tokens)
                targets[claim] = target_id, name
                if record:
                    roles[record].add(claim)
            elif tag == "place":
                body, ordinal, length, child = parts
                if body not in owners:
                    continue
                claims = (child,) if child in targets else roles.get(child, ())
                for claim in claims:
                    account(body, tuple(map(int, ordinal.split("."))), int(length), claim)
            else:
                raise ValueError(f"Unknown record type {tag}")

    if count != len(files) or len(origins - set(paths)) or sum(expected.values()) != original["relations"]["imported module"]:
        raise ValueError(f"Incomplete export, {count} files and {sum(expected.values())} imports")
    if observed != expected:
        missing, extra = expected - observed, observed - expected
        raise ValueError(f"Missing {missing.total()} {missing.most_common(2)}, excess {extra.total()} {extra.most_common(2)}")
    controls = check_sources(root, paths, files, places, targets)
    if controls["files"] != len(local) or controls["ordered_imports"] != observed.total():
        raise ValueError(f"Incomplete source controls {controls}")
    content = {file: body for file, _, body in files}
    cones = [import_cone(entry, local, content, places, targets) for entry in entries]
    return dict(source=source, database=database, witness=witness, collection=collection, source_check=controls,
                import_cones=cones,
                files=count, modules=len(local), importing_files=len(origins),
                claims=len(expected), occurrences=observed.total(), by_target=coverage,
                distinct_local=len(referenced & local.keys()), outside=sorted(referenced - local.keys()),
                examples=examples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("readings", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--entry", action="append", default=[],
                        help="Follow witnessed module imports from this local module. Repeat for other entries.")
    args = parser.parse_args()
    result = verify(args.data, args.readings, args.export, args.entry)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    print(result["source"], result["modules"], "modules,", result["claims"], "claims,", result["by_target"])
