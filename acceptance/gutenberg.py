"""Identify Gutenberg editions from their own headers and fetch one declared mirror selection."""
import argparse
import csv
from pathlib import Path
import re
import subprocess
import tempfile

MIRROR = "rsync://rsync.ibiblio.org/gutenberg-epub"
CATALOG = Path(__file__).resolve().parents[1] / "gutenberg.tsv"
START = re.compile(rb"^\s*\*{3}\s*START OF (?:THE|THIS) PROJECT GUTENBERG (?:EBOOK|ETEXT)\b", re.I)
NUMBER = re.compile(rb"\b(?:ebook|etext)\s*#\s*(\d+)\b", re.I)


def identity(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected an ordinary book file at {path}")
    ids = set()
    with path.open("rb") as stream:
        for line in stream:
            ids.update(int(x) for x in NUMBER.findall(line))
            if START.match(line.removeprefix(b"\xef\xbb\xbf")):
                ids.update(int(x) for x in re.findall(rb"\b(?:ebook|etext)\s+(\d+)\s*\*{3}", line, re.I))
                break
        else:
            raise ValueError(f"No Gutenberg start marker in {path.name}")
    if len(ids) != 1:
        raise ValueError(f"Expected one eBook ID in {path.name}, got {sorted(ids)}")
    return ids.pop()


def selection(rows):
    books, names = {}, set()
    for number, filename in rows:
        if not re.fullmatch(r"[1-9][0-9]*", number) or not re.fullmatch(r"[\w.-]+\.txt", filename):
            raise ValueError(f"Invalid eBook entry {number} {filename}")
        if int(number) in books or filename.casefold() in names:
            raise ValueError(f"Duplicate eBook or target {number} {filename} (existing {books.get(int(number))})")
        books[int(number)] = filename
        names.add(filename.casefold())
    if not books:
        raise ValueError("No Gutenberg books selected")
    return dict(sorted(books.items()))


def read_catalog(path=CATALOG):
    with path.open(encoding="utf-8") as handle:
        return selection(csv.reader(handle, delimiter="\t"))


def inventory(directory, exclude=()):
    rows, errors = [], []
    for path in sorted(directory.glob("*.txt")):
        if path.name in exclude:
            continue
        try:
            rows.append((str(identity(path)), path.name))
        except ValueError as ex:
            errors.append(str(ex))
    if errors:
        raise ValueError("\n".join(errors))
    return selection(rows)


def acquire(origin, directory, books):
    if origin != MIRROR or directory.is_symlink():
        raise ValueError("Unexpected Gutenberg mirror or destination")
    directory.mkdir(parents=True, exist_ok=True)
    requested = {}
    for number, filename in books.items():
        path = directory / filename
        if path.exists() or path.is_symlink():
            if identity(path) != number:
                raise ValueError(f"Conflicting eBook already present at {path}")
        else:
            requested[number] = f"{number}/pg{number}.txt"
    if not requested:
        return
    with tempfile.TemporaryDirectory(dir=directory.parent) as scratch:
        subprocess.run(["rsync", "--times", "--contimeout=30", "--timeout=90", "--files-from=-",
                        origin + "/", scratch + "/"], input="".join(p + "\n" for p in requested.values()),
                       text=True, check=True)
        for number, relpath in requested.items():
            if identity(Path(scratch) / relpath) != number:
                raise ValueError(f"Mirror returned the wrong eBook for {relpath}")
        for number, relpath in requested.items():
            (directory / books[number]).hardlink_to(Path(scratch) / relpath)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--fetch", metavar="MIRROR")
    parser.add_argument("--exclude", action="append", default=[], help="Omit a named local derivative during inventory")
    args = parser.parse_args()
    if args.fetch:
        if args.exclude:
            parser.error('Exclusions apply to inventory only')
        acquire(args.fetch, args.directory, read_catalog())
    else:
        for number, name in inventory(args.directory, args.exclude).items():
            print(number, name, sep="\t")
