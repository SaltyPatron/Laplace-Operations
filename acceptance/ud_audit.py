"""Measure UD releases from raw CoNLL-U without loading a database or moving source records."""
import argparse
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import sys
import tempfile

OPS = Path(__file__).resolve().parents[1]


def inspect_file(stream, report, file, observed=None):
    totals, labels, flags = report["counts"], report["relations"], report["misc"]
    parents, roles, forms = [], [], {}
    length = index = 0
    has_extra = has_range = has_empty = False
    for raw in stream:
        if raw.startswith(b"#"):
            continue
        if raw.strip():
            cols = raw.rstrip(b"\r\n").split(b"\t")
            totals["rows"] += 1
            if len(cols) != 10:
                totals["wrong_width"] += 1
                continue
            key, word, lemma, pos, xpos, feats, head, rel, deps, misc = cols
            if misc != b"_":
                for f in misc.split(b"|"):
                    flags[f.split(b"=",1)[0].decode()] += 1
            if b"-" in key:
                totals["multiword_ranges"] += 1
                has_range = True
                continue
            if observed is not None and word in observed and pos != b"_":
                observed[word][pos.decode()] += 1
            if deps != b"_":
                for dep in deps.split(b"|"):
                    totals["enhanced_edges"] += 1
                    if dep != head + b":" + rel:
                        totals["enhanced_different"] += 1
                        has_extra = True
            if b"." in key:
                totals["empty_nodes"] += 1
                has_empty = True
                continue
            length += 1
            report["upos"][pos.decode()] += 1
            totals["words"] += 1
            if not key.isdigit() or int(key) != length:
                totals["nonconsecutive"] += 1
            parents.append(int(head) if head.isdigit() else -1)
            roles.append(rel)
            labels[rel.decode()] += 1
            if word in forms:
                totals["repeated_occurrences"] += 1
                if forms[word] != (pos, lemma, rel):
                    totals["repeated_with_different_analysis"] += 1
            else:
                forms[word] = (pos, lemma, rel)
            if b":" in rel:
                totals["subtypes"] += 1
            if pos == b"_":
                totals["missing_upos"] += 1
            continue
        if not length:
            continue
        index += 1
        totals["sentences"] += 1
        totals["with_extra_edges"] += has_extra
        totals["with_ranges"] += has_range
        totals["with_empty_nodes"] += has_empty
        if parents.count(0)!=1 or min(parents)<0 or max(parents)>length or b"_" in roles:
            totals["incomplete_or_invalid_tree"] += 1
        else:
            # Iterative parent walk, no recursion limit and no cycle hangs.
            depth = [0] + [-1] * length
            for i in range(1, length+1):
                if depth[i] != -1:
                    continue
                todo = []
                while depth[i] == -1:
                    todo.append(i)
                    depth[i] = -2
                    i = parents[i-1]
                if depth[i] == -2:
                    totals["cyclic_trees"] += 1
                    break
                while todo:
                    child = todo.pop()
                    depth[child] = depth[parents[child-1]] + 1
            else:
                height = max(depth) - 1
                report["head_edges"][height] += 1
                if height > report["deepest"].get("edges",-1):
                    report["deepest"] = dict(file=file, record=index, words=length, edges=height,
                                             relations=Counter(r.decode() for r in roles))
        parents, roles, forms = [], [], {}
        length = 0
        has_extra = has_range = has_empty = False
    if length:
        raise ValueError(f"No terminating delimiter: {file}")


def audit(root, snapshot=None, forms=None):
    from itertools import chain
    report = dict(counts=Counter(), relations=Counter(), upos=Counter(), misc=Counter(), head_edges=Counter(),
                  deepest={}, languages={}, files={})
    if snapshot:
        directory = root / snapshot["sources"]["universal-dependencies"]
        paths = sorted(root / name for name in snapshot["files"] if name.endswith(".conllu"))
    else:
        directory = root / "UD-Treebanks"
        releases = sorted(p for p in directory.glob("ud-treebanks-*") if p.is_dir())
        if len(releases) != 1:
            raise ValueError(f"Cannot identify a unique UD directory in {directory}: {releases}")
        release, = releases
        report["release"] = release.name
        paths = sorted(release.rglob("*.conllu"))
    if not paths:
        raise ValueError("No CoNLL-U data")
    if forms is not None:
        report["file_bytes"] = {}
    for path in paths:
        file = path.relative_to(directory).as_posix()
        code = path.name.split("_",1)[0]
        report["languages"].setdefault(code, []).append(path.parent.name)
        before = report["counts"]["sentences"]
        digest = hashlib.sha256()
        with path.open("rb") as f:
            def read():
                for line in f:
                    digest.update(line)
                    yield line
            inspect_file(chain(read(), [b"\n"]), report, file, forms)
            if forms is not None:
                report["file_bytes"][file] = f.tell()
        if snapshot and digest.hexdigest()!=snapshot["files"][path.relative_to(root).as_posix()][1]:
            raise ValueError(f"Snapshot mismatch for {file}")
        report["files"][file] = [digest.hexdigest(), report["counts"]["sentences"]-before]
    report["languages"] = {c:sorted(set(v)) for c,v in report["languages"].items()}
    if forms is not None:
        report["forms"] = {word.decode(): counts for word, counts in forms.items()}
    return report


def check_archive(root, report):
    """Bind the extracted UD inputs to their sibling archive without extracting it."""
    import tarfile
    release = report["release"]
    archive = root / "UD-Treebanks" / (release + ".tgz")
    remaining = set(report["files"])
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            if not member.name.endswith(".conllu"):
                continue
            name = member.name.removeprefix("./")
            if name not in remaining or not member.isfile():
                raise ValueError(f"Unexpected or duplicate archive entry {name}")
            with stream.extractfile(member) as data:
                digest = hashlib.file_digest(data, "sha256").hexdigest()
            if report["files"][name][0] != digest:
                raise ValueError(f"Archive differs from extracted file {name}")
            remaining.remove(name)
    if remaining:
        raise ValueError(f"Inputs absent from archive: {sorted(remaining)}")
    return {"archive": archive.name, "matched": len(report["files"])}


def local_audit(root, words, archive):
    report = audit(root, forms={word.encode(): Counter() for word in words})
    if archive:
        report["archive_check"] = check_archive(root, report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Read this pinned release in HART-CLOUD instead of local staging data")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--local", type=Path, help="Audit a local ingest root containing UD-Treebanks")
    parser.add_argument("--form", action="append", default=[], help="Count exact FORM/UPOS pairs in local inputs")
    parser.add_argument("--archive", action="store_true", help="Require byte parity with the local release archive")
    args = parser.parse_args()
    if args.local:
        if args.worker or args.snapshot:
            parser.error("--local and remote modes are mutually exclusive")
        print(json.dumps(local_audit(args.local, args.form, args.archive), sort_keys=True))
        sys.exit(0)
    if args.form or args.archive:
        parser.error("--form and --archive require --local")
    from installed_parity import linux, linux_files
    if args.worker:
        from cloud_corpus import load_snapshot, mounted
        with tempfile.TemporaryDirectory() as work:
            snapshot = load_snapshot(args.snapshot) if args.snapshot else None
            context = mounted(snapshot, Path(work)) if snapshot else nullcontext(Path(linux("hart-server")["data"]))
            with context as root:
                print(json.dumps(audit(root,snapshot), sort_keys=True))
    else:
        sys.path.insert(0,str(OPS/"installation"))
        from linux_job import package, execute
        name = "acceptance/ud_audit.py"
        files = list(package("Laplace-Operations", OPS, [name, "acceptance/cloud_corpus.py", "acceptance/publisher_fetch.py", "acceptance/gutenberg.py",
                     *linux_files("hart-cloud" if args.snapshot else "hart-server")]))
        params = ["ionice","-c","3","nice","-n","19","python3","-B",name,"--worker"]
        if args.snapshot:
            files.append(("Laplace-Operations/snapshot.json",args.snapshot.read_bytes()))
            params.extend(["--snapshot","snapshot.json"])
        sys.exit(execute("hart-cloud" if args.snapshot else "hart-server", files, params, capture=False, timeout=None).returncode)
