"""Unpack only the verified November source tree. Do not run Lean or Lake."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import os
import ntpath
from itertools import islice
from pathlib import Path, PureWindowsPath
import tarfile

ARCHIVE_HASH = "9631b4f020199e580ba86178cb56c6e9b09f690c2369a80dc4334aa93f49c7fc"


def sha256(file):
    with file.open("rb") as src:
        digest = hashlib.sha256()
        for block in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def reserved(component):
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(component)
    return PureWindowsPath(component).is_reserved() or component.endswith((" ", "."))


def verified_entries(workers, members, write):
    # Python 3.10 on staging has no Executor.map buffersize. Never queue
    # the entire archive. Preserve the original member order in the receipt.
    while batch := list(islice(members, 128)):
        yield from workers.map(write, batch)


def unpack(folder):
    archive = folder / "lean.tar.gz"
    if sha256(archive) != ARCHIVE_HASH:
        raise ValueError("Unexpected archive, see https://math.mit.edu/~drew/grh/")
    final = folder / "lean"
    stage = folder if final.is_dir() else folder / ".extract"
    def write_verified(entry):
        name, data = entry
        item = stage / name
        if not item.exists():
            with item.open("xb") as dst:
                dst.write(data)
        digest = hashlib.sha256(data).hexdigest()
        if hashlib.sha256(item.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unpacked bytes differ: {item}")
        return name, digest, len(data), data.count(b"\n")

    seen = set()
    directories = set()
    base = stage.resolve()
    modules = size = lines = 0
    index = folder / "verification"
    index.mkdir(exist_ok=True)
    temp = index / "SHA256SUMS.sources.partial"
    def entries(tf):
        for member in tf:
            name = member.name
            if (not member.isfile() or not name.startswith("lean/") or "\\" in name
                    or any(p in ("", ".", "..") or ":" in p or reserved(p) for p in name.split("/"))
                    or name.casefold() in seen):
                raise ValueError(f"Invalid or duplicate member: {name}")
            seen.add(name.casefold())
            item = stage / name
            if item.parent not in directories:
                if not item.parent.resolve().is_relative_to(base):
                    raise ValueError(name)
                item.parent.mkdir(exist_ok=True, parents=True)
                directories.add(item.parent)
            if item.is_symlink():
                raise ValueError(name)
            yield name, tf.extractfile(member).read()

    with (tarfile.open(archive, "r|gz") as tf,
          temp.open("w", encoding="utf-8", newline="\n") as out,
          ThreadPoolExecutor(max_workers=12) as workers):
        for name, digest, length, count in verified_entries(workers, entries(tf), write_verified):
            if name.endswith(".lean"):
                modules += 1
                lines += count
                size += length
            out.write(f"{digest}  {name}\n")
            if modules and modules % 20000 == 0:
                print(f"{modules} verified", flush=True)
    if (len(seen), modules, size, lines) != (175190, 175187, 1030531854, 17374215):
        raise ValueError((len(seen), modules, size, lines))
    # Reject stale extra files under the admitted root on a resumed extraction.
    actual = {path.relative_to(stage).as_posix().casefold() for path in (stage / "lean").rglob("*")
              if path.is_file()}
    if actual != seen:
        raise ValueError("Unpacked file set differs from the pinned archive")
    if stage != folder:
        (stage / "lean").rename(final)
        stage.rmdir()
    inventory = index / "SHA256SUMS.sources"
    if inventory.exists() and sha256(inventory) == sha256(temp):
        temp.unlink()
    else:
        temp.replace(inventory)
    print(f"{final}: verified {modules} modules, {size} bytes, {lines} lines")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    root = parser.parse_args().folder.resolve()
    if os.name == "nt" and not str(root).startswith("\\\\?\\"):
        root = Path("\\\\?\\" + str(root))
    unpack(root)
