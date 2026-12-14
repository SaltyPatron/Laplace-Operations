"""Regional job. Publish immutable original files and unmodified archive members."""
import base64
import concurrent.futures
import http.client
import urllib.parse
import urllib.request
import zipfile
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import tarfile
import threading
from contextlib import closing, ExitStack

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS / "acceptance"))
from publisher_fetch import acquire, inventory
import gutenberg


def declarations(ops, recipes, names):
    rows = [line.split("\t") for line in (ops / "data.tsv").read_text().splitlines()
            if line and not line.startswith("#")]
    selected = {}
    for name in names:
        prefix = "root $LAPLACE_DATA/"
        roots = {line[len(prefix):].split("/")[0] for line in
                 (recipes / name / "source").read_text().splitlines() if line.startswith(prefix)}
        matches = {row[0] for row in rows if row[0].replace("{edition}", "*") in roots
                   and row[1] not in ("held", "extract") and (row[2].startswith("https://") or
                   (row[1] == "gutenberg" and row[2] == gutenberg.MIRROR))}
        if len(matches) != 1:
            raise ValueError(f"{name} must select exactly one publisher data set")
        selected[name] = matches.pop()
    return selected, [row for row in rows if row[0] in selected.values()]


def fetch(sets, rows, work):
    root = work / "data"
    root.mkdir()
    acquire(OPS, root, list(dict.fromkeys(key.removesuffix("-{edition}") for key in sets.values())))
    sources = {}
    for name, pattern in sets.items():
        matches = [p.name for p in root.glob(pattern.replace("{edition}", "*")) if p.is_dir()]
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

        # Small XML collections share one TLS connection per worker. Keep the
        # create-only condition for every object, including the final receipt.
        local = threading.local()
        def upload(name):
            return put(local.client, bucket, token, f"{prefix}/data/{name}", directory / name,
                       manifest["files"][name])
        names = sorted(manifest["files"])
        with ExitStack() as stack:
            clients = [http.client.HTTPSConnection("storage.googleapis.com", timeout=120) for _ in range(16)]
            for client in clients:
                stack.callback(client.close)
            pool = iter(clients)
            def connect():
                local.client = next(pool)
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(clients), initializer=connect) as executor:
                manifest["generations"] = dict(zip(names, executor.map(upload, names)))
        # The release is visible to admission only after every object has a receipt.
        receipt = work / "manifest.json"
        receipt.write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
        with closing(http.client.HTTPSConnection("storage.googleapis.com", timeout=120)) as client:
            generation = put(client, bucket, token, f"{prefix}/manifest.json", receipt, None)
        print(f"Published {len(names)} objects, manifest generation {generation}")


if __name__ == "__main__":
    publish()
