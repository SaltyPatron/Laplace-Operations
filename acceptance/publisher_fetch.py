"""Exercise data.sh against an empty root and compare the exact files with a corpus installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys


def inventory(root, sets):
    files = {}
    for name in sets:
        directory = root / name
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError(f"Missing or redirected corpus directory: {name}")
        for path in directory.rglob("*"):
            if ".git" in path.parts or path.name == ".landed":
                continue
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink: {path.relative_to(root)}")
            if path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                files[path.relative_to(root).as_posix()] = [path.stat().st_size, digest.hexdigest()]
    return files


def acquire(operations, fresh, sets):
    """Run one declared fetch into an empty directory. Never mix editions."""
    if not sets or any(fresh.iterdir()):
        raise ValueError("Publisher acquisition needs a selection and an empty directory")
    subprocess.run(["bash", str(operations / "data.sh"), "fetch", *sets],
                   env=dict(os.environ, LAPLACE_DATA=str(fresh)), check=True, stdout=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operations", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("sets", nargs="+")
    args = parser.parse_args()
    declared = {line.split("\t")[0].removesuffix("-{edition}"): line.split("\t")[0] for line in
                (args.operations / "data.tsv").read_text().splitlines() if line and not line.startswith("#")}
    if not set(args.sets) <= declared.keys():
        parser.error("Select declared corpus sets by the names in data.tsv")
    def roots(directory):
        return sorted({entry.name for name in args.sets
                       for entry in directory.glob(declared[name].replace("{edition}", "*")) if entry.is_dir()})
    reference = args.reference.resolve(strict=True)
    expected = inventory(reference, roots(reference))
    if not expected:
        parser.error("The reference has no files for these sets")
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve(strict=True), prefix="publisher-") as work:
        fresh = Path(work)
        acquire(args.operations, fresh, args.sets)
        delivered = roots(fresh)
        if not all(any(root == name or root.startswith(name + "-") for root in delivered) for name in args.sets):
            raise SystemExit("Publisher did not deliver all requested sets")
        actual = inventory(fresh, delivered)
        changed = sorted(key for key in actual.keys() & expected.keys() if actual[key] != expected[key])
        print(json.dumps(dict(files=len(actual), bytes=sum(size for size, _ in actual.values()),
                              matched=sum(actual[key] == expected.get(key) for key in actual),
                              missing=sorted(expected.keys() - actual.keys()), changed=changed,
                              extra=sorted(actual.keys() - expected.keys()), fetch_exit=0)))
        if not actual or actual != expected:
            raise SystemExit("Publisher inputs do not reproduce the installed corpus")


if __name__ == "__main__":
    main()
