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


def summarize(lines, names):
    result = {name: {"status": "unreported", "recipes": {}, "uncovered": 0} for name in names}
    current = None
    for line in lines:
        header = re.fullmatch(r"laplace ingest\s+plan\s+([a-z0-9-]+)", line.strip())
        if header:
            current = result[header[1]]
            continue
        state = re.match(r"^\s*\d+\s+([a-z0-9-]+)\s+(.+?)(?:\s{2,}|$)", line.rstrip())
        if state and state[1] in result:
            result[state[1]]["status"] = state[2]
        if current is not None:
            recipe = re.fullmatch(r"\s+([\w.-]+)\s+(\d+) files?\s*", line)
            if recipe:
                current["recipes"][recipe[1]] = int(recipe[2])
            if line.startswith("uncovered\t"):
                current["uncovered"] += 1
    return result


def installed():
    prefix = Path("/opt/laplace")
    share = prefix / "share/laplace"
    env = dict(os.environ, LD_LIBRARY_PATH=str(prefix / "lib"), LAPLACE_DATA="/vault/Data",
               LAPLACE_MODELS="/vault/models", LAPLACE_RECIPES=str(share / "recipes"),
               LAPLACE_MANIFEST=str(share / "manifest"), LAPLACE_TIER0=str(share / "tier0.bin"),
               LAPLACE_FLAGS=str(share / "tier0.flags"), LAPLACE_CHESS=str(share / "tier0.chess"),
               LAPLACE_HIGHWAY=str(share / "highway.bin"), LAPLACE_GRAMMARS=str(prefix / "lib/grammars"))
    env.pop("LAPLACE_INGEST_PROGRESS_PATH", None)
    engine = str(prefix / "bin/laplace")
    return prefix, share, engine, env


def report(args, work):
    host = args.host
    if socket.gethostname().split(".")[0] != host:
        raise ValueError("Unexpected source host")
    prefix, share, engine, env = installed()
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
    if args.snapshot:
        if host != "hart-cloud":
            raise ValueError("Remote snapshots are only read in the cloud region")
        from cloud_corpus import load_snapshot, mounted
        release = load_snapshot(args.snapshot)
        inputs = mounted(release, work)
        public = [name for name in public if name in release["sources"]]
    names = [name for name in public if not args.select or name in args.select]
    if not names or set(args.select or []) - set(names):
        raise ValueError("No such public source in this selection")
    with inputs as root:
        env["LAPLACE_DATA"] = str(root)
        return inspect(prefix, env, cmd, names, sources, args, root)


def inspect(prefix, env, cmd, names, sources, args, root):
    if args.inspect:
        paths = [(root / name).resolve(strict=True) for name in args.inspect]
        if len(set(paths))!=len(paths) or any(not p.is_relative_to(root) or not p.is_file() for p in paths):
            raise ValueError("Expected distinct corpus files")
        return subprocess.run([*cmd, "--no-load", "-j", str(args.threads), *map(str,paths)],
                              env=env, cwd=root).returncode
    with subprocess.Popen([*cmd, "--plan", "-j", "1", *names], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1) as process:
        result = summarize(process.stdout, names)
    print(json.dumps(dict(host=args.host, candidate=args.candidate, release=(prefix / "lib/.laplace-source-revision").read_text().strip(),
                          catalog=len(sources), plan_exit=process.returncode, planned=result), indent=2))
    return process.returncode or int(any(row["status"] != "planned" for row in result.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["hart-cloud", "hart-server"])
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--candidate", action="store_true", help="Test checkout source selections and WordNet registries without changing the installation")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--native-base", default="HEAD", help="Installed Native revision for candidate registry deltas")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--select", nargs="+", help="Plan a source subset in dependency order")
    group.add_argument("--inspect", nargs="+", help="Exercise relative corpus files with --no-load")
    parser.add_argument("--threads", type=int, default=1)
    args = parser.parse_args()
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
    inputs = list(package("Laplace-Operations", OPS, [script, LIST.name]))
    argv = ["ionice", "-c", "3", "nice", "-n", "19", "python3", "-B", script, args.host, "--worker"]
    if args.snapshot:
        inputs += list(package("Laplace-Operations", OPS, ["acceptance/cloud_corpus.py", "acceptance/publisher_fetch.py"]))
        inputs.append(("Laplace-Operations/snapshot.json", args.snapshot.read_bytes()))
        argv.extend(["--snapshot", "snapshot.json"])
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
                               "recipes/conceptnet/source", "recipes/tatoeba/source"]))
        argv.append("--candidate")
    if args.select:
        argv.extend(["--select", *args.select])
    if args.inspect:
        argv.extend(["--inspect", *args.inspect, "--threads", str(args.threads)])
    sys.exit(execute(args.host, inputs, argv, capture=False, timeout=None).returncode)
