"""Regional job. Publish immutable original files and unmodified archive members."""
import base64
import concurrent.futures
import http.client
import urllib.parse
import urllib.request
import zipfile
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import tarfile
import threading
from contextlib import closing, ExitStack

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS / "acceptance"))
from publisher_fetch import acquire, inventory
import gutenberg


PACK_THRESHOLD = 4000


def is_public_declaration(row):
    _, kind, origin, _ = row[:4]
    if kind in ("held", "extract"):
        return False
    if origin.startswith("https://"):
        return True
    if kind == "gutenberg" and origin == gutenberg.MIRROR:
        return True
    if kind == "notation" and origin == "corpora/notation.tsv":
        return True
    if kind == "wikidata-cartridge" and bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", origin)):
        return True
    return False


def _dataset_stage_pattern(row):
    ds, kind, _, into = row[:4]
    if kind == "wikidata-cartridge":
        return f"Wikidata/{into}".strip("/")
    return ds.replace("{edition}", "*")


def declarations(ops, recipes, names):
    rows = [line.split("\t") for line in (ops / "data.tsv").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")]
    selected = {}
    for name in names:
        prefix = "root $LAPLACE_DATA/"
        rel_roots = {line[len(prefix):].strip("/") for line in
                     (recipes / name / "source").read_text(encoding="utf-8").splitlines() if line.startswith(prefix)}
        top_roots = {rel.split("/")[0] for rel in rel_roots}
        matches = set()
        for row in rows:
            if not is_public_declaration(row):
                continue
            if row[1] == "wikidata-cartridge":
                stage_rel = _dataset_stage_pattern(row)
                if any(rel == stage_rel or rel.startswith(stage_rel + "/") for rel in rel_roots):
                    matches.add(row[0])
            elif row[0].replace("{edition}", "*") in top_roots:
                matches.add(row[0])
        if len(matches) != 1:
            raise ValueError(f"{name} must select exactly one publisher data set")
        selected[name] = matches.pop()
    return selected, [row for row in rows if row[0] in selected.values()]


def fetch(sets, rows, work):
    root = work / "data"
    root.mkdir()
    acquire(OPS, root, list(dict.fromkeys(key.removesuffix("-{edition}") for key in sets.values())))
    rows_by_set = {}
    for row in rows:
        rows_by_set.setdefault(row[0], []).append(row)
    sources = {}
    for name, dataset in sets.items():
        ds_rows = rows_by_set.get(dataset, [])
        if ds_rows and ds_rows[0][1] == "wikidata-cartridge":
            rel = _dataset_stage_pattern(ds_rows[0])
            matches = [rel] if (root / PurePosixPath(rel)).is_dir() else []
        else:
            matches = [p.name for p in root.glob(dataset.replace("{edition}", "*")) if p.is_dir()]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one fetched edition for {name}")
        sources[name] = matches[0]
    files = inventory(root, sources.values())
    if not all(any(key.startswith(directory + "/") for key in files) for directory in sources.values()):
        raise ValueError("Missing publisher files")
    manifest = dict(sources=sources, order=list(sets), declarations=rows, files=files)
    for dataset, kind, _, target in rows:
        if kind == "gutenberg":
            books = gutenberg.read_catalog()
            if gutenberg.inventory(root / dataset / target) != books:
                raise ValueError("Gutenberg editions differ from the selection")
            manifest["ebooks"] = {str(n): f"{dataset}/{target}/{name}" for n, name in books.items()}
    return manifest


def pack_directory(directory, source_dir, files, dest_archive):
    """Pack a high-file-count dataset directory into one deterministic verified .tar.gz."""
    prefix = source_dir + "/"
    members = sorted(key for key in files if key.startswith(prefix))
    if not members:
        raise ValueError(f"No files to pack for {source_dir}")
    with dest_archive.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for rel in members:
                    path = directory / PurePosixPath(rel)
                    data = path.read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    if [len(data), digest] != files[rel]:
                        raise ValueError(f"Input changed while packing: {rel}")
                    info = tarfile.TarInfo(rel)
                    info.size = len(data)
                    info.mode = 0o444
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
    sha = hashlib.sha256()
    with dest_archive.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
        size = stream.tell()
    return size, sha.hexdigest(), len(members)



def put(client, bucket, token, name, path, expected):
    # Content-MD5 lets GCS reject an incomplete transfer. SHA-256 binds later reads.
    md5, sha = hashlib.md5(usedforsecurity=False), hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            md5.update(chunk)
            sha.update(chunk)
        size = stream.tell()
        if expected and [size, sha.hexdigest()] != expected:
            raise ValueError(f"Input changed during acquisition: {name}")
        digest = base64.b64encode(md5.digest()).decode()
        url = f"/upload/storage/v1/b/{bucket}/o?" + urllib.parse.urlencode(
            dict(name=name, ifGenerationMatch=0, uploadType="media"))
        stream.seek(0)
        client.request("POST", url, body=stream, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/octet-stream",
            "Content-Length": str(size), "Content-MD5": digest})
        with client.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"GCS HTTP {response.status} for {name}")
            result = json.load(response)
    if (result["bucket"], result["name"], int(result["size"]), result["md5Hash"]) != (bucket, name, size, digest):
        raise RuntimeError(f"Upload receipt mismatch for {name}")
    return result["generation"]


def archive_members(directory, manifest):
    members = {}
    for dataset, kind, origin, into in manifest["declarations"]:
        if kind == "archive":
            suffixes = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".zip")
            target = Path(into)
            if into.endswith(suffixes):
                name, target = target.name, target.parent
            else:
                name = Path(urllib.parse.urlsplit(origin).path).name
            source = f"{dataset}/.archive/{name}"
        elif kind == "extract":
            source, target = f"{dataset}/{origin}", Path(into)
        else:
            continue
        if source.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
            with tarfile.open(directory / source, "r|*") as archive:
                for entry in archive:
                    if entry.isdir():
                        continue
                    path = (Path(dataset) / target / entry.name).as_posix()
                    if not entry.isfile() or path in members or path not in manifest["files"]:
                        raise ValueError(f"Unexpected tar member {path}")
                    with archive.extractfile(entry) as handle:
                        sha = hashlib.file_digest(handle, "sha256").hexdigest()
                    if [entry.size, sha] != manifest["files"][path]:
                        raise ValueError(f"Changed tar member {path}")
                    members[path] = source
            continue
        if not source.endswith(".zip"):
            raise ValueError(f"Unsupported archive {source}")
        with zipfile.ZipFile(directory / source) as archive:
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                path = (Path(dataset) / target / entry.filename).as_posix()
                if path in members or path not in manifest["files"]:
                    raise ValueError(f"Ambiguous archive member {path}")
                with archive.open(entry) as handle:
                    sha = hashlib.file_digest(handle, "sha256").hexdigest()
                if [entry.file_size, sha] != manifest["files"][path]:
                    raise ValueError(f"Changed archive member {path}")
                members[path] = source
    return members


def publish():
    sets, rows = json.loads((OPS / "selection.json").read_text())
    bucket, release = os.environ["BUCKET"], os.environ["RELEASE"]
    prefix = "corpus/releases/" + release
    request = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(request, timeout=10) as response:
        token = json.load(response)["access_token"]
    with tempfile.TemporaryDirectory(dir=OPS) as temp:
        work = Path(temp)
        manifest = fetch(sets, rows, work)
        directory = work / "data"
        manifest.update(schema="laplace.corpus/v1", bucket=bucket, release=release,
                        members=archive_members(directory, manifest))

        # Partition dataset roots: small/medium sets publish individual objects for read-only
        # gcsfuse mounts; very large file counts (e.g. Alpoge 175k Lean files) pack into a
        # single verified deterministic tar.gz object to avoid 175k GCS API POSTs and timeouts.
        unique_dirs = sorted(set(manifest["sources"].values()))
        dir_counts = {d: sum(1 for k in manifest["files"] if k.startswith(d + "/")) for d in unique_dirs}
        packed_dirs = [d for d in unique_dirs if dir_counts[d] > PACK_THRESHOLD]
        packed_prefixes = tuple(d + "/" for d in packed_dirs)
        direct_names = sorted(k for k in manifest["files"] if not k.startswith(packed_prefixes))

        manifest["generations"] = {}
        if direct_names:
            local = threading.local()
            def upload(name):
                return put(local.client, bucket, token, f"{prefix}/data/{name}", directory / name,
                           manifest["files"][name])
            with ExitStack() as stack:
                clients = [http.client.HTTPSConnection("storage.googleapis.com", timeout=120) for _ in range(16)]
                for client in clients:
                    stack.callback(client.close)
                pool = iter(clients)
                def connect():
                    local.client = next(pool)
                with concurrent.futures.ThreadPoolExecutor(max_workers=len(clients), initializer=connect) as executor:
                    manifest["generations"] = dict(zip(direct_names, executor.map(upload, direct_names)))

        if packed_dirs:
            archives = {}
            with closing(http.client.HTTPSConnection("storage.googleapis.com", timeout=600)) as client:
                for source_dir in packed_dirs:
                    slug = source_dir.replace("/", "__")
                    archive_path = work / f"{slug}.tar.gz"
                    size, sha, count = pack_directory(directory, source_dir, manifest["files"], archive_path)
                    obj_rel = f"archives/{slug}.tar.gz"
                    gen = put(client, bucket, token, f"{prefix}/{obj_rel}", archive_path, [size, sha])
                    archive_path.unlink()
                    archives[source_dir] = dict(object=obj_rel, bytes=size, sha256=sha, generation=gen, files=count)
            manifest["archives"] = archives

        # The release is visible to admission only after every object has a receipt.
        receipt = work / "manifest.json"
        receipt.write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
        with closing(http.client.HTTPSConnection("storage.googleapis.com", timeout=120)) as client:
            generation = put(client, bucket, token, f"{prefix}/manifest.json", receipt, None)
        print(f"Published {len(direct_names)} direct objects + {len(packed_dirs)} packed archives, manifest generation {generation}")


if __name__ == "__main__":
    publish()
