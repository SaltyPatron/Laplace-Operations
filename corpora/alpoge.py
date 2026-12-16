"""Prepare the published November edition in LAPLACE_DATA for normal Engine admission."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil

from riemann import checked
from unpack_alpoge import ARCHIVE_HASH, sha256, unpack

NOTE = "3fc97784b71ddd44ff8aa0a177e99622a1c61b13cfa843a0989ee4a7a0cfeb8d"
BASE = "https://alpo.ge/"


def november(root, offline=False):
    home = root / "Alpoge"
    final = home / "rh-2026-11-20"
    if offline and not final.is_dir():
        raise FileNotFoundError(final)
    work = final if final.is_dir() else home / ".rh-2026-11-20.partial"
    archive = work / "lean.tar.gz"
    parts = home / "rh-2026-11-20-original-parts"
    pins = [row.split("  ") for row in Path(__file__).with_suffix(".sha256").read_text(encoding="ascii").splitlines()]
    if [name for digest, name in pins] != [f"lean.tar.gz.part{i:02d}" for i in range(1, 15)]:
        raise ValueError("Invalid November part inventory")
    if not archive.exists():
        if offline:
            raise FileNotFoundError(archive)

        def fetch(pin):
            digest, name = pin
            checked(parts / name, BASE + name, digest, False, limit=18000000)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(fetch, pins))
        work.mkdir(exist_ok=True, parents=True)
        partial = archive.with_suffix(".partial")
        with partial.open("wb") as joined:
            for _, name in pins:
                with (parts / name).open("rb") as src:
                    shutil.copyfileobj(src, joined)
        if sha256(partial) != ARCHIVE_HASH:
            raise ValueError("Joined November archive failed SHA256 verification")
        partial.replace(archive)

    checked(work / "remark.pdf", BASE + "remark.pdf", NOTE, offline)
    manifest = ["file\turl\tsha256", f"remark.pdf\t{BASE}remark.pdf\t{NOTE}",
                f"lean.tar.gz\thttps://math.mit.edu/~drew/grh/\t{ARCHIVE_HASH}"]
    if parts.exists():
        for digest, name in pins:
            if sha256(parts / name) != digest:
                raise ValueError(f"November archive part changed: {name}")
            manifest.append(f"../{parts.name}/{name}\t{BASE}{name}\t{digest}")
    inventory = work / "verification/sources.tsv"
    expected = ("\n".join(manifest) + "\n").encode()
    if inventory.exists() and inventory.read_bytes() != expected:
        raise ValueError("November source inventory mismatch")
    unpack(work)
    if not inventory.exists():
        inventory.write_bytes(expected)
    if work != final:
        work.rename(final)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=os.environ.get("LAPLACE_DATA"))
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if not args.root:
        parser.error("Set LAPLACE_DATA or --root")
    root = args.root.resolve()
    if os.name == "nt" and not str(root).startswith("\\\\?\\"):
        root = Path("\\\\?\\" + str(root))
    november(root, args.offline)
