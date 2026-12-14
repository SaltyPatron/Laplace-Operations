"""Read a pinned GCS release from the installed Engine without a corpus replica."""
import argparse
from contextlib import contextmanager, ExitStack
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile

from publisher_fetch import inventory
import gutenberg

OPS = Path(__file__).resolve().parents[1]


def load_snapshot(path):
    pin = json.loads(path.read_text(encoding="utf-8-sig"))
    if "manifest_generation" not in pin:
        return pin
    bucket, release, gen = pin["bucket"], pin["release"], pin["manifest_generation"]
    if (not re.fullmatch("[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", bucket)
            or not re.fullmatch("[0-9a-f-]{36}", release) or not re.fullmatch("[1-9][0-9]*", gen)):
        raise ValueError("Invalid manifest reference")
    uri = f"gs://{bucket}/corpus/releases/{release}/manifest.json#{gen}"
    data = subprocess.check_output(["gcloud", "storage", "cat", uri], timeout=60)
    if hashlib.sha256(data).hexdigest() != pin["manifest_sha256"]:
        raise ValueError("Unexpected manifest digest")
    snapshot = json.loads(data)
    if (snapshot["bucket"], snapshot["release"]) != (bucket, release):
        raise ValueError("Manifest belongs to a different release")
    validate_release(snapshot)
    return snapshot


@contextmanager
def release_roots(snapshots, directory):
    """Expose independent pinned sets together. No corpus bytes cross the controller."""
    root = directory / "data"
    root.mkdir()
    with ExitStack() as stack:
        for snapshot in snapshots:
            prefix = stack.enter_context(verified_release(snapshot))
            for name in sorted(set(snapshot["sources"].values())):
                if len(PurePosixPath(name).parts) != 1 or name in (".", "..", "/"):
                    raise ValueError("Expected a single dataset directory")
                dest = root / name
                if dest.is_symlink() or dest.exists():
                    raise ValueError(f"Conflicting dataset releases for {name}")
                stack.enter_context(read_only_mount(snapshot, prefix + "/" + name, dest))
        yield root


def validate_release(snapshot):
    if snapshot["schema"] != "laplace.corpus/v1" or not re.fullmatch("[0-9a-f-]{36}", snapshot["release"]):
        raise ValueError("Unknown release format")
    expected = snapshot["files"]
    if not expected or expected.keys() != snapshot["generations"].keys():
        raise ValueError("Missing pinned object generation")
    for name, (size, digest) in expected.items():
        path = PurePosixPath(name)
        if (path.is_absolute() or len(path.parts) < 2 or path.as_posix() != name or "\\" in name or
                path.parts[0] not in snapshot["sources"].values() or ".." in path.parts or size < 0 or
                not re.fullmatch("[0-9a-f]{64}", digest) or
                not re.fullmatch("[1-9][0-9]*", snapshot["generations"][name])):
            raise ValueError("Invalid pinned input")
    if {PurePosixPath(key).parts[0] for key in expected} != set(snapshot["sources"].values()):
        raise ValueError("Incomplete release")


def check_objects(snapshot, prefix):
    uri = f"gs://{snapshot['bucket']}/{prefix}/"
    rows = json.loads(subprocess.check_output(["gcloud", "storage", "ls", "--recursive", "--json", uri],
                                               timeout=120))
    actual = {item["metadata"]["name"]: (str(item["metadata"]["generation"]), int(item["metadata"]["size"]))
              for item in rows if "name" in item.get("metadata", {}) and "generation" in item["metadata"]}
    expected = {prefix + "/" + name: (version, snapshot["files"][name][0])
                for name, version in snapshot["generations"].items()}
    if actual != expected:
        raise ValueError(f"Pinned paths, sizes or versions differ ({len(actual)} observed, {len(expected)} expected)")


@contextmanager
def verified_release(snapshot):
    validate_release(snapshot)
    prefix = "corpus/releases/" + snapshot["release"] + "/data"
    stored = json.loads(subprocess.check_output(["gcloud", "storage", "cat",
        f"gs://{snapshot['bucket']}/corpus/releases/{snapshot['release']}/manifest.json"], timeout=60))
    if stored != snapshot:
        raise ValueError("The supplied manifest differs from the published release")
    check_objects(snapshot, prefix)
    yield prefix
    check_objects(snapshot, prefix)


@contextmanager
def mounted(snapshot, directory):
    with verified_release(snapshot) as prefix:
        with read_only_mount(snapshot, prefix, directory / "objects") as mount:
            yield mount


@contextmanager
def read_only_mount(snapshot, prefix, mount):
    mount.mkdir()
    subprocess.run(["gcsfuse", "--implicit-dirs", "--o", "ro", "--only-dir", prefix,
                    "--log-severity", "error", snapshot["bucket"], str(mount)], check=True, stdout=subprocess.DEVNULL)
    try:
        if not os.path.ismount(mount) or not os.statvfs(mount).f_flag & os.ST_RDONLY:
            raise RuntimeError("Expected read-only corpus mount")
        yield mount
    finally:
        subprocess.run(["fusermount3", "-u", str(mount)], check=True)


# The first deployment used SHA-addressed tar archives. Keep their replay path
# separate from the read-only mount used by all new publisher acquisitions.
def restore(root, source, spec, bucket):
    sha, generation = spec["sha256"], spec["generation"]
    if not re.fullmatch("[0-9a-f]{64}", sha) or not re.fullmatch("[1-9][0-9]*", generation):
        raise ValueError("Invalid immutable object reference")
    path = root / "source.tar.gz"
    if not 0 < spec["bytes"] < shutil.disk_usage(root).free:
        raise ValueError("Object exceeds available scratch storage")
    uri = f"gs://{bucket}/corpus/sha256/{sha}.tar.gz#{generation}"
    subprocess.run(["gcloud", "storage", "cp", "--quiet", uri, str(path)], check=True)
    if path.stat().st_size != spec["bytes"] or archive_sha256(path) != sha:
        raise ValueError("Corpus digest mismatch")
    count, total = unpack(path, root, source)
    path.unlink()
    print(f"{source} verified {count} files, {total} bytes", file=sys.stderr, flush=True)


def unpack(path, root, source):
    count = total = 0
    with tarfile.open(path, mode="r|gz") as tar:
        for member in tar:
            name = PurePosixPath(member.name)
            target = root / name
            if (not member.isfile() or len(name.parts) < 2 or name.parts[0] != source
                    or {"..", ".git", ".landed"}.intersection(name.parts) or "\\" in member.name
                    or not target.resolve().is_relative_to(root / source)
                    or not 0 <= member.size < shutil.disk_usage(root).free):
                raise ValueError("Invalid or oversized corpus member")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output, tar.extractfile(member) as data:
                shutil.copyfileobj(data, output, 1024 * 1024)
            total += member.size
            count += 1
    if not count:
        raise ValueError("Empty corpus snapshot")
    return count, total


def resolve_sources(names, recipes, catalog, candidates):
    """Bind each installed recipe to one published data set. Reject held or ambiguous editions."""
    allowed = set()
    for line in catalog.read_text(encoding="utf-8-sig").splitlines():
        if line and not line.startswith("#"):
            name, kind, origin, _ = line.split("\t")
            if kind not in ("held", "extract") and (origin.startswith("https://") or
                    (kind == "gutenberg" and origin == gutenberg.MIRROR)):
                allowed.add(name.replace("{edition}", "*"))
    selected = {}
    for name in names:
        if not re.fullmatch("[a-z0-9][a-z0-9-]*", name):
            raise ValueError("Invalid recipe declaration")
        prefix = "root $LAPLACE_DATA/"
        roots = {line[len(prefix):].split("/")[0] for line in
                 (recipes / name / "source").read_text().splitlines() if line.startswith(prefix)}
        matches = [item for item in candidates if re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]*", item)
                   and any(fnmatchcase(item, pattern) for pattern in roots)
                   and any(fnmatchcase(item, pattern) for pattern in allowed)]
        if len(matches) != 1:
            raise ValueError(f"{name} requires one public source edition, found {len(matches)}")
        selected[name] = matches[0]
    if not selected or len(selected) != len(names):
        raise ValueError("Empty or duplicated required sources")
    return selected



def archive_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def published_releases(rows, recipes):
    from corpus_plan import published
    releases = []
    for key, members in published(rows).items():
        release = load_snapshot(OPS / "cloud" / (key + ".json"))
        candidates = sorted(set(release["sources"].values()))
        if release["sources"] != resolve_sources(members, recipes, OPS / "data.tsv", candidates):
            raise ValueError(f"Release membership mismatch for {key}")
        for dataset, kind, _, target in release["declarations"]:
            if kind == "gutenberg":
                expected = {str(n): f"{dataset}/{target}/{filename}"
                            for n, filename in gutenberg.read_catalog().items()}
                if release.get("ebooks") != expected or not set(expected.values()) <= set(release["files"]):
                    raise ValueError("Gutenberg selection differs from the pinned release")
        releases.append(release)
    return releases


def worker(args, installation):
    if socket.gethostname().split(".")[0] != installation["host"] or os.geteuid() == 0:
        raise ValueError("Run as the unprivileged cloud operator")
    recipes = Path(installation["machine"]["LAPLACE_INSTALL_PREFIX"]) / "share/laplace/recipes"
    names = installation["required_sources"]
    if args.published:
        from corpus_plan import read_list
        rows = read_list()
        releases = published_releases(rows, recipes)
        requested = [row["source"] for row in rows if row["release"] != "-"]
        if not set(names) <= set(requested):
            raise ValueError("Publication omits an installation prerequisite")
        names = requested
    else:
        snapshot = load_snapshot(args.snapshot)
        bucket = snapshot["bucket"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", bucket):
            raise ValueError("Invalid bucket")
        candidates = list(snapshot.get("objects", snapshot["sources"].values()))
        selected = resolve_sources(names, recipes, OPS / "data.tsv", candidates)
        if (snapshot["sources"] != selected or set(candidates) != set(selected.values())
                or snapshot["order"] != names):
            raise ValueError("Snapshot and required recipe inputs disagree")
    command = ["bash", "ingest.sh", "--installed"]
    if args.operation == "plan":
        command.append("--plan")
    elif args.operation == "inspect":
        command.append("--no-load")

    def run(root):
        subprocess.run([*command, *names], check=True, env=dict(os.environ, LAPLACE_DATA=str(root)))

    with tempfile.TemporaryDirectory(prefix="laplace-corpus-") as work:
        directory = Path(work).resolve()
        if args.published:
            with release_roots(releases, directory) as root:
                run(root)
        elif "schema" in snapshot:
            with mounted(snapshot, directory) as root:
                if args.operation == "plan":
                    if inventory(root, selected.values()) != snapshot["files"]:
                        raise ValueError("Mounted publisher SHA-256 check failed")
                    print(f"Verified {len(snapshot['files'])} files on read-only GCS mount", flush=True)
                run(root)
        else:
            for source in dict.fromkeys(selected.values()):
                restore(directory, source, snapshot["objects"][source], bucket)
            run(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("plan", "inspect", "ingest"))
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--snapshot", type=Path)
    selection.add_argument("--published", action="store_true", help="Use all pinned corpus-v1 sources in dependency order")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    installation = json.loads((OPS / "installation/hart-cloud.json").read_text())
    if args.worker:
        return worker(args, installation)
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    script = "acceptance/cloud_corpus.py"
    files = [script, "acceptance/gutenberg.py", "gutenberg.tsv", "acceptance/publisher_fetch.py", "installation/hart-cloud.json",
             "data.tsv", "operation-lock.sh", "operation-events.sh", "machine-env.py", "laplace.env", "ingest.sh"]
    sources = list(package("Laplace-Operations", OPS, files))
    argv = ["python3", "-B", script, args.operation, "--worker"]
    if args.published:
        from corpus_plan import published, read_list
        sources += list(package("Laplace-Operations", OPS, ["acceptance/corpus_plan.py", "corpus-v1.tsv",
            *(f"cloud/{key}.json" for key in published(read_list()))]))
        argv.append("--published")
    else:
        argv.extend(["--snapshot", "snapshot.json"])
        manifest = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        sources.append(("Laplace-Operations/snapshot.json", json.dumps(manifest).encode()))
    result = execute(installation["host"], sources, argv, capture=False, timeout=None)
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
