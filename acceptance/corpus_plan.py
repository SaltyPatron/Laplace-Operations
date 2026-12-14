"""Check the versioned source list against an installed Engine without admitting data."""
import argparse
from contextlib import nullcontext
import shutil
import tempfile
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

OPS = Path(__file__).resolve().parents[1]
LIST = OPS / "corpus-v1.tsv"


def read_list(path=LIST):
    with path.open(encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    names = [r["source"] for r in rows]
    if (not names or len(set(names)) != len(names) or any(not r["selection"] or not r["purpose"]
            or not re.fullmatch("[a-z0-9-]+", r["source"]) for r in rows)):
        raise ValueError("Incomplete or duplicated corpus selection")
    return rows


def published(rows):
    """Keep release membership beside the source selection. Local roots never enter the publisher."""
    groups = {}
    for row in rows:
        key = row["release"]
        if key == "-":
            continue
        if row["purpose"] == "local" or not re.fullmatch("[a-z0-9][a-z0-9.-]+", key):
            raise ValueError(f"Invalid release for {row['source']}")
        groups.setdefault(key, []).append(row["source"])
    if not groups:
        raise ValueError("No releases in the selected catalog")
    return groups


def check_order(rows, sources):
    known = set()
    for row in rows:
        name = row["source"]
        if name not in sources:
            raise ValueError("Missing source: " + name)
        missing = set(sources[name]["after"]) - known
        if missing:
            raise ValueError(f"{name} missing earlier prerequisites {sorted(missing)}")
        known.add(name)
    if set(sources) != known:
        raise ValueError(f"Unclassified sources: {sorted(set(sources) - known)}")


def summarize(lines, names, *, root=None, include_paths=False):
    """Preserve Engine selection, explicit omissions and unsupported files separately."""
    result = {name: dict(status="unreported", recipes={}, uncovered=0, omitted=0,
                         uncovered_extensions={}, omitted_extensions={}) for name in names}
    current = None
    def relative(path):
        # The Engine quotes tabs and backslashes in file lines. Keep that encoding
        # and never send an absolute machine path in the file inventory.
        base = str(root).rstrip("/") + "/" if root else ""
        return path[len(base):] if base and path.startswith(base) else Path(path).name
    for line in lines:
        header = re.fullmatch(r"laplace ingest\s+plan\s+([a-z0-9-]+)", line.strip())
        if header:
            current = result[header[1]]
            continue
        state = re.match(r"^\s*\d+\s+([a-z0-9-]+)\s+(.+?)(?:\s{2,}|$)", line.rstrip())
        if state and state[1] in result:
            result[state[1]]["status"] = state[2]
            if state[2] != "planned":
                result[state[1]]["detail"] = line[state.end():].strip()
        if current is not None:
            multiple = re.search(r"its root matches (\d+) directories: it takes the last by name, (.+)$", line)
            if multiple:
                current["root_matches"] = int(multiple[1])
                current["selected_root"] = relative(multiple[2])
            recipe = re.fullmatch(r"\s+([\w.-]+)\s+(\d+) files?\s*", line)
            if recipe:
                key = recipe[1]
                current["recipes"][key] = current["recipes"].get(key, 0) + int(recipe[2])
            category, sep, path = line.rstrip("\r\n").partition("\t")
            if sep and category == "member":
                current["selected_members"] = current.get("selected_members", 0) + 1
                if include_paths:
                    current.setdefault("member_paths", []).append(relative(path))
            if sep and category in ("uncovered", "omitted"):
                current[category] += 1
                by_suffix = current[category + "_extensions"]
                suffix = Path(path).suffix or "(none)"
                by_suffix[suffix] = by_suffix.get(suffix, 0) + 1
                if include_paths:
                    current.setdefault(category + "_paths", []).append(relative(path))
    for entry in result.values():
        entry["selected_files"] = sum(entry["recipes"].values())
        for category in ("uncovered", "omitted", "member"):
            entry.get(category + "_paths", []).sort()
            if include_paths:
                entry.setdefault(category + "_paths", [])
    return result


def installed():
    from installed_parity import linux
    host = socket.gethostname().split(".")[0].lower()
    if host not in ("hart-server", "hart-cloud"):
        raise ValueError("Unexpected Linux installation")
    config = linux(host)
    share, release = config["share"], config["release"]
    prepared = config["artifacts"]["tier0"].parent
    grammars = share / "grammars" if "revisions" in config else release / "lib/grammars"
    revision = (config["revisions"]["Laplace-Engine"] if "revisions" in config else
                (release / "lib/.laplace-source-revision").read_text().strip())
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "LAPLACE_"))}
    env.update(config["connection"], LAPLACE_DATA=config["data"], LAPLACE_MODELS=config["models"],
               LAPLACE_RECIPES=str(share / "recipes"), LAPLACE_MANIFEST=str(share / "manifest"),
               LAPLACE_CHESS=str(prepared / "tier0.chess"), LAPLACE_GRAMMARS=str(grammars),
               LAPLACE_FIRMWARE=str(share / "firmware/program.firmware"))
    for key, path in config["artifacts"].items():
        env["LAPLACE_" + key.upper()] = str(path)
    return revision, share, str(config["engine"]), env


def report(args, work):
    host = args.host
    if socket.gethostname().split(".")[0] != host:
        raise ValueError("Unexpected source host")
    revision, share, engine, env = installed()
    if args.candidate:
        # Overlay only the checkout inputs selected for this check. Rebuild a
        # private ROM and refuse to renumber any of the installed slots.
        for subdir in ("manifest", "recipes"):
            shutil.copytree(share / subdir, work / subdir)
        shutil.copytree(OPS / "candidate/recipes", work / "recipes", dirs_exist_ok=True)
        expected = json.loads((OPS / "candidate/registries.json").read_text())
        def matches():
            return all(hashlib.sha256((work / path).read_bytes().replace(b"\r\n",b"\n")).hexdigest()==value
                       for path,value in expected.items())
        if not matches():
            patch = OPS / "candidate/registry.patch"
            if not patch.stat().st_size:
                raise ValueError("Select the Native revision installed on the target with --native-base")
            subprocess.run(["git","apply",str(patch)], cwd=work, check=True)
            if not matches():
                raise ValueError("Patched registries disagree with checkout")
        slots = Path("manifest/slots/lexfile.tsv")
        if not (work / slots).read_text().startswith((share / slots).read_text()):
            raise ValueError("Candidate would change existing slots")
        env.update(LAPLACE_MANIFEST=str(work / "manifest"), LAPLACE_RECIPES=str(work / "recipes"),
                   LAPLACE_HIGHWAY=str(work / "highway.bin"))
        subprocess.run([engine, "highway", "-o", env["LAPLACE_HIGHWAY"]], env=env, check=True, stdout=sys.stderr)
    cmd = [engine, "ingest"]
    catalog = json.loads(subprocess.check_output([*cmd, "--catalog"], env=env))
    sources = {row["name"]: row for row in catalog["sources"]}
    rows = read_list()
    check_order(rows, sources)
    public = [row["source"] for row in rows if row["purpose"] != "local"]
    inputs = nullcontext(Path(env["LAPLACE_DATA"]))
    if args.snapshot or args.published:
        if host != "hart-cloud":
            raise ValueError("Remote snapshots are only read in the cloud region")
        from cloud_corpus import load_snapshot, published_releases, release_roots
        releases = (published_releases(rows, Path(env["LAPLACE_RECIPES"])) if args.published
                    else [load_snapshot(path) for path in args.snapshot])
        inputs = release_roots(releases, work)
        public = [name for name in public if any(name in r["sources"] for r in releases)]
    names = [name for name in public if not args.select or name in args.select]
    if not names or set(args.select or []) - set(names):
        raise ValueError("No such public source in this selection")
    with inputs as root:
        env["LAPLACE_DATA"] = str(root)
        return inspect(revision, env, cmd, names, sources, args, root, public, rows)


def inspect(revision, env, cmd, names, sources, args, root, public, rows):
    if args.inspect:
        paths = [root / name for name in args.inspect]
        allowed = root.resolve()
        resolved = [p.resolve(strict=True) for p in paths]
        if len(set(resolved))!=len(paths) or any(not p.is_relative_to(allowed) or not p.is_file() for p in resolved):
            raise ValueError("Expected distinct corpus files")
        return subprocess.run([*cmd, "--no-load", "-j", str(args.threads), *map(str,paths)],
                              env=env, cwd=root).returncode
    required = set(names)
    for name in reversed(public):
        if name in required:
            required.update(sources[name]["after"])
    missing = sorted(required - set(public))
    names = [name for name in public if name in required]
    with subprocess.Popen([*cmd, "--plan", "-j", "1", *names], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1) as process:
        result = summarize(process.stdout, names, root=root, include_paths=args.file_decisions)
    for name, entry in result.items():
        entry["after"] = sources[name]["after"]
        entry["reads"] = sources[name]["reads"]
        if "zip" in sources[name]:
            entry["zip"] = sources[name]["zip"]
    selections = {row["source"]: row for row in rows if row["source"] in result}
    print(json.dumps(dict(host=args.host, candidate=args.candidate, release=revision,
                          catalog=len(sources), plan_exit=process.returncode, missing_dependencies=missing,
                          planned=result, selections=selections), indent=2))
    return process.returncode or int(bool(missing) or any(row["status"] != "planned" for row in result.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["hart-cloud", "hart-server"])
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--candidate", action="store_true", help="Test checkout source selections and WordNet registries without changing the installation")
    releases = parser.add_mutually_exclusive_group()
    releases.add_argument("--snapshot", type=Path, action="append", help="Repeat for dependencies in separate pinned releases")
    releases.add_argument("--published", action="store_true", help="Read all releases named by corpus-v1.tsv")
    parser.add_argument("--native-base", default="HEAD", help="Installed Native revision for candidate registry deltas")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--select", nargs="+", help="Plan a source subset in dependency order")
    group.add_argument("--inspect", nargs="+", help="Exercise relative corpus files with --no-load")
    parser.add_argument("--file-decisions", action="store_true", help="Include source-relative selected ZIP members, omitted and unsupported file paths")
    parser.add_argument("--threads", type=int, default=1)
    args = parser.parse_args()
    if args.inspect and args.file_decisions:
        parser.error("--file-decisions applies only to a plan")
    if args.native_base != "HEAD" and not args.candidate:
        parser.error("--native-base requires --candidate")
    if args.threads < 1 or (not args.inspect and args.threads != 1):
        parser.error("Threads must be positive and apply only to --inspect")
    if args.worker:
        with tempfile.TemporaryDirectory() as work:
            sys.exit(report(args, Path(work)))
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    script = "acceptance/corpus_plan.py"
    from installed_parity import linux_files
    inputs = list(package("Laplace-Operations", OPS, [script, LIST.name, *linux_files(args.host)]))
    argv = ["ionice", "-c", "3", "nice", "-n", "19", "python3", "-B", script, args.host, "--worker"]
    if args.published:
        inputs += list(package("Laplace-Operations", OPS, [f"cloud/{key}.json" for key in published(read_list())]))
        argv.append("--published")
    if args.snapshot or args.published:
        inputs += list(package("Laplace-Operations", OPS, ["acceptance/cloud_corpus.py", "acceptance/publisher_fetch.py", "acceptance/gutenberg.py", "gutenberg.tsv", "data.tsv"]))
        for i, path in enumerate(args.snapshot or []):
            inputs.append((f"Laplace-Operations/snapshot-{i}.json", path.read_bytes()))
            argv.extend(["--snapshot", f"snapshot-{i}.json"])
    if args.candidate:
        if args.native_base!="HEAD" and not re.fullmatch("[a-f0-9]{7,40}",args.native_base):
            parser.error("Expected a Native commit id")
        native = OPS.parent / "Laplace-Native"
        registry = ["manifest/slots/" + name + ".tsv" for name in ("lexfile","Synset","edges-Synset")]
        expected = {name:hashlib.sha256((native / name).read_bytes().replace(b"\r\n",b"\n")).hexdigest()
                    for name in registry}
        patch = subprocess.check_output(["git","-C",str(native),"diff","--no-ext-diff",args.native_base,"--",*registry])
        inputs.extend([("Laplace-Operations/candidate/registry.patch",patch),
                       ("Laplace-Operations/candidate/registries.json",json.dumps(expected).encode())])
        inputs.extend(package("Laplace-Operations/candidate", OPS.parent / "Laplace-Engine",
                              ["recipes/iso-639/source", "recipes/wiktionary/source", "recipes/wn-lmf.recipe",
                               "recipes/conceptnet/source", "recipes/tatoeba/source", "recipes/wsd-evaluation-framework/source"]))
        argv.append("--candidate")
    if args.file_decisions:
        argv.append("--file-decisions")
    if args.select:
        argv.extend(["--select", *args.select])
    if args.inspect:
        argv.extend(["--inspect", *args.inspect, "--threads", str(args.threads)])
    sys.exit(execute(args.host, inputs, argv, capture=False, timeout=None).returncode)
