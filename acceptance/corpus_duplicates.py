"""Compare the actual inputs that can supply competing votes for one release."""
import argparse
import gzip
import hashlib
import json
import subprocess
import socket
from pathlib import Path
import sys
import zipfile

from installed_parity import linux, linux_files

OPS = Path(__file__).resolve().parents[1]


def fingerprint(path):
    opener = gzip.open if path.suffix==".gz" else open
    with opener(path, "rb") as data:
        return stream_fingerprint(data)


def stream_fingerprint(data):
    sha = hashlib.sha256()
    size = rows = 0
    terminal = True
    for block in iter(lambda: data.read(1024 * 1024), b""):
        size += len(block)
        sha.update(block)
        rows += block.count(b"\n")
        terminal = block.endswith(b"\n")
    return dict(bytes=size, sha256=sha.hexdigest(), line_breaks=rows, lines=rows + int(not terminal))


def subtitle_packages(root):
    """Discover the archive and loose sides once, retaining exact publisher tags."""
    base = root / "OpenSubtitles"
    archives = {p.name.removesuffix(".txt.zip"): p for p in base.glob("*.txt.zip")}
    extracted = {}
    for path in base.rglob("OpenSubtitles.*-*.*"):
        _, pair, side = path.name.split(".", 2)
        if side not in pair.split("-"):
            continue
        files = extracted.setdefault(pair, {})
        if side in files or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Empty or duplicate OPUS side {pair}/{side}")
        files[side] = path
    for pair in sorted(archives.keys() | extracted.keys()):
        sides = pair.split("-")
        if len(sides) != 2 or not all(sides) or sides[0] == sides[1]:
            raise ValueError(f"Invalid OPUS pair {pair}")
        files = extracted.get(pair, {})
        if files and set(sides) != files.keys():
            raise ValueError(f"Incomplete extracted OPUS pair {pair}")
        if pair not in archives:
            yield pair, files, None, {}
            continue
        with zipfile.ZipFile(archives[pair]) as archive:
            members = {}
            for side in sides:
                name = f"OpenSubtitles.{pair}.{side}"
                entries = [e for e in archive.infolist() if e.filename == name]
                if len(entries) != 1 or not entries[0].file_size:
                    raise ValueError(f"Missing or ambiguous OPUS member {name}")
                members[side] = entries[0]
            yield pair, files, archive, members


def subtitles(root, verify=False):
    """Read original OPUS members in place. Only emit identifiers, counts and hashes."""
    result = {}
    for pair, files, archive, entries in subtitle_packages(root):
        plain = {s: fingerprint(f) for s, f in files.items()}
        members = {}
        for side, info in entries.items():
            members[side] = dict(bytes=info.file_size)
            if verify or files:
                with archive.open(info) as data:
                    members[side] = stream_fingerprint(data)
                if members[side]["bytes"] != info.file_size:
                    raise ValueError(f"Short read for {info.filename}")
        for group in (plain, members):
            if group and len({entry.get("lines") for entry in group.values()}) != 1:
                raise ValueError(f"Unequal alignment sides {pair}")
        status = ("identical" if members == plain else "different") if members and plain else (
            "archive_only" if members else "extracted_only")
        result[pair] = dict(status=status, archive=members, extracted=plain)
    if not result:
        raise ValueError("No OPUS pairs")
    return result


def audio(path):
    ids = {}
    with path.open("rb") as stream:
        for row in stream:
            sentence, recording, other = row.rstrip(b"\r\n").split(b"\t",2)
            key = (int(sentence), int(recording))
            if key in ids:
                raise ValueError("Duplicate sentence/recording within " + path.name)
            ids[key] = hashlib.sha256(other).digest()
    return ids


def compare(root):
    main = audio(root / "Tatoeba/sentences_with_audio.csv")
    older = audio(root / "Tatoeba/audio/sentences_with_audio.csv")
    shared = main.keys() & older.keys()
    print(json.dumps(dict(audio=dict(main=len(main), alternate=len(older), same_keys=len(shared),
                                     changed_attribution=sum(main[k]!=older[k] for k in shared)),
                          conceptnet={p.name:fingerprint(p) for p in sorted((root / "ConceptNet").glob("*csv*"))}),
                     indent=2))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--subtitles", action="store_true", help="Compare OPUS archives and expanded pairs")
    parser.add_argument("--verify-archives", action="store_true", help="Stream both sides of every OPUS archive")
    parser.add_argument("--check-reader", action="store_true", help="Exercise installed staging ZIP ingestion on isolated files without database writes")
    args = parser.parse_args()
    if args.check_reader and (args.subtitles or args.verify_archives):
        parser.error("Use --check-reader by itself to exercise the installed reader")
    if args.verify_archives and not args.subtitles:
        parser.error("--verify-archives requires --subtitles")
    if args.worker:
        if args.check_reader:
            from corpus_plan import installed
            revision, share, engine, env = installed()
            print(f"Installed staging Engine {revision}", flush=True)
            sys.exit(subprocess.run([sys.executable, "-B", "../Laplace-Engine/tests/zip-input.py", engine,
                                     "--recipes", str(share / "recipes")], env=env, timeout=300).returncode)
        config = linux("hart-server")
        root = Path(config["data"])
        if args.subtitles:
            host = socket.gethostname().split(".")[0].lower()
            if host != "hart-server":
                raise ValueError("Unexpected subtitle source host")
            pairs = subtitles(root, args.verify_archives)
            print(json.dumps(dict(host=host, revisions=config["revisions"], pairs=pairs), sort_keys=True))
            sys.exit(int(any(p["status"] == "different" for p in pairs.values())))
        compare(root)
    else:
        sys.path.insert(0,str(OPS/"installation"))
        from linux_job import package, execute
        script="acceptance/corpus_duplicates.py"
        files = [script, *linux_files("hart-server")]
        if args.check_reader:
            files.append("acceptance/corpus_plan.py")
        inputs = list(package("Laplace-Operations", OPS, files))
        if args.check_reader:
            inputs.extend(package("Laplace-Engine", OPS.parent / "Laplace-Engine", ["tests/zip-input.py"]))
        sys.exit(execute("hart-server",inputs,
            ["ionice","-c","3","nice","-n","19","python3","-B",script,"--worker",*sys.argv[1:]],capture=False,timeout=None).returncode)
