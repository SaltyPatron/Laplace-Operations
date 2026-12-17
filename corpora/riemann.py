"""Stage pinned proof sources under LAPLACE_DATA. Never execute downloaded code."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import hashlib
import os
import re
import time
import urllib.request

REPO = "openai/math/0a7d702ba75db81ba09de7600adeefcd637588c1"
CHECKS = "mrubinst/openai-erh-lean-check/d6688059aef3c856f3b6b372d318e895600049f2"
PAPER = "preprints/The-extended-Riemann-hypothesis-for-Dedekind-zeta-functions-December-11-2026/"
BASE = "https://raw.githubusercontent.com/"
USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai)"


def checked(path, url, digest, offline, limit=2097152):
    def valid(data):
        if len(digest) == 40:
            blob = b"blob %d\0" % len(data) + data
            return hashlib.sha1(blob).hexdigest() == digest
        return hashlib.sha256(data).hexdigest() == digest

    if path.exists():
        data = path.read_bytes()
        if not valid(data):
            raise ValueError(f"Local checksum mismatch: {path}")
        return data
    if offline:
        raise FileNotFoundError(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=35) as response:
                data = response.read(limit+1)
            if len(data) > limit or not valid(data):
                raise ValueError(f"Unexpected source bytes: {url}")
            temp = path.with_name(path.name + ".partial")
            temp.write_bytes(data)
            temp.replace(path)
            return data
        except (OSError, ValueError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def december(root, offline):
    dest = root / "OpenAI-Math/erh-2026-12-12"
    work = dest if dest.exists() else dest.with_name(".erh-2026-12-12.partial")
    if offline and not dest.exists():
        raise FileNotFoundError(dest)
    inputs = {}

    def add(repo, name, key, relative=None):
        local = relative or name
        inputs[local] = (BASE + repo + "/" + name, key)
        return checked(work / local, *inputs[local], offline)

    modules = add(CHECKS, "erh.modules", "4e12bed1636f163c32f8e244d9d50c37f07c272f",
                  "verification/erh.modules").decode().splitlines()
    sums = add(CHECKS, "SHA256SUMS.sources", "d94c17d566365d220e0f0b6ae0961f2a5008a183",
               "verification/SHA256SUMS.sources").decode().splitlines()
    files = {}
    for row in sums:
        digest, name = row.split("  ", 1)
        if not re.fullmatch(r"[a-f0-9]{64}", digest) or not re.fullmatch(r"(?:\w+/)+\w+\.lean", name):
            raise ValueError(row)
        files[name] = digest
    if (len(files) != 1083 or len(sums) != len(files) or len(modules) != len(files)
            or {m.replace(".", "/") + ".lean" for m in modules} != files.keys()):
        raise ValueError("Module closure mismatch")
    for name, key in [("LICENSE", "261eeb9e9f8b2b4b0d119366dda99c6fd7d35c64"),
                      ("lean/lean-toolchain", "ba8ebf2dbaf6a668cd2a0e086186d6d569b69ff5"),
                      ("lean/lake-manifest.json", "96a8aea368379c8c445bd622c6b98fde7659f45e")]:
        add(REPO, name, key)
    docs = sum(len(add(REPO, PAPER+name, key)) for name, key in [
        ("README.md", "10a0a62f8c44ed750c832eab601e294a4b28c2e1"),
        ("paper.pdf", "6d405a2fb3399f6a47c2b7ce703a712a78b405cd"),
        ("build/main.tex", "d2783a3cb8cda729d9eec750c3a06c4036ba12ce")])

    def get_module(item):
        name, key = item
        return len(add(REPO, "lean/" + name, key))

    total = 0
    with ThreadPoolExecutor(max_workers=8) as workers:
        for i, size in enumerate(workers.map(get_module, files.items()), 1):
            total += size
            if i % 100 == 0:
                print(f"{i} modules verified", flush=True)
    if total != 8200227 or docs != 1839708:
        raise ValueError("December source size mismatch")
    manifest = "file\turl\tsha256\n" + "".join(
        f"{name}\t{url}\t{hashlib.sha256((work/name).read_bytes()).hexdigest()}\n"
        for name, (url, _) in sorted(inputs.items()))
    receipt = work / "verification/sources.tsv"
    if receipt.exists() or offline:
        if receipt.read_bytes() != manifest.encode():
            raise ValueError("December inventory changed")
    else:
        receipt.write_bytes(manifest.encode())
    actual = {f.relative_to(work).as_posix() for f in work.rglob("*") if f.is_file()}
    if actual != set(inputs) | {"verification/sources.tsv"}:
        raise ValueError("Unexpected file in corpus")
    if work != dest:
        work.rename(dest)
    print(f"{dest}: {len(files)} Lean modules {total} bytes, manuscript {docs} bytes")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--root", type=Path, default=os.environ.get("LAPLACE_DATA"))
    args.add_argument("--offline", action="store_true")
    opts = args.parse_args()
    if not opts.root:
        args.error("Set LAPLACE_DATA or --root")
    december(opts.root, opts.offline)
