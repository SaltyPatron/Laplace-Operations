"""Stage OEIS bulk sequence catalog (names.gz + stripped.gz) into granular Laplace TSV projections."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

NAMES_URL = "https://oeis.org/names.gz"
STRIPPED_URL = "https://oeis.org/stripped.gz"
USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai)"
ANUM_RE = re.compile(r"\bA\d{6}\b")

NOTICE = (
    "Derived from the On-Line Encyclopedia of Integer Sequences (OEIS, https://oeis.org/), "
    "subject to the OEIS End-User License Agreement (https://oeis.org/wiki/The_OEIS_End-User_License_Agreement). "
    "Verbatim upstream archives are retained under originals/.\n"
)


def fetch_file(url: str, dest: Path, fetch: bool) -> tuple[int, str]:
    if fetch or not dest.exists():
        print(f"Downloading {url}...", flush=True)
        req = Request(url, headers={"User-Agent": USER_AGENT})
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".partial")
        h = hashlib.sha256()
        total = 0
        with urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                total += len(chunk)
        tmp.replace(dest)
        return total, h.hexdigest()
    h = hashlib.sha256()
    with dest.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return dest.stat().st_size, h.hexdigest()


def clean(s: str) -> str:
    return " ".join(s.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def stage(root: Path, fetch: bool = False):
    originals = root / "originals"
    projection = root / "projection"
    originals.mkdir(parents=True, exist_ok=True)
    projection.mkdir(parents=True, exist_ok=True)

    names_gz = originals / "names.gz"
    stripped_gz = originals / "stripped.gz"
    n_bytes, n_sha = fetch_file(NAMES_URL, names_gz, fetch)
    s_bytes, s_sha = fetch_file(STRIPPED_URL, stripped_gz, fetch)

    terms_by_id: dict[str, tuple[str, str]] = {}
    with gzip.open(stripped_gz, "rt", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            if not raw or raw.startswith("#"):
                continue
            parts = raw.strip().split(None, 1)
            if len(parts) != 2 or not parts[0].startswith("A"):
                continue
            seq_id = parts[0]
            nums = [t for t in parts[1].strip(",").split(",") if t]
            if not nums:
                continue
            prefix = " ".join(nums[:16])
            full = " ".join(nums[:64])
            terms_by_id[seq_id] = (prefix, full)

    seq_path = projection / "sequences.tsv"
    xref_path = projection / "crossrefs.tsv"
    tmp_seq = seq_path.with_suffix(".tsv.partial")
    tmp_xref = xref_path.with_suffix(".tsv.partial")

    n_seq = 0
    n_xref = 0
    with gzip.open(names_gz, "rt", encoding="utf-8", errors="replace") as fh, \
            tmp_seq.open("w", encoding="utf-8", newline="\n") as seq_out, \
            tmp_xref.open("w", encoding="utf-8", newline="\n") as xref_out:
        seq_out.write("id\tname\tprefix\tterms\n")
        xref_out.write("id\treference\n")
        for raw in fh:
            if not raw or raw.startswith("#"):
                continue
            parts = raw.strip().split(None, 1)
            if len(parts) != 2 or not parts[0].startswith("A"):
                continue
            seq_id = parts[0]
            desc = clean(parts[1])
            if not desc:
                continue
            prefix, full = terms_by_id.get(seq_id, ("", ""))
            seq_out.write(f"{seq_id}\t{desc}\t{prefix}\t{full}\n")
            n_seq += 1
            seen = set()
            for ref in ANUM_RE.findall(desc):
                if ref != seq_id and ref not in seen:
                    seen.add(ref)
                    xref_out.write(f"{seq_id}\t{ref}\n")
                    n_xref += 1

    tmp_seq.replace(seq_path)
    tmp_xref.replace(xref_path)

    (root / "NOTICE.txt").write_text(NOTICE, encoding="utf-8", newline="\n")
    manifest = {
        "names.gz": {"url": NAMES_URL, "bytes": n_bytes, "sha256": n_sha},
        "stripped.gz": {"url": STRIPPED_URL, "bytes": s_bytes, "sha256": s_sha},
        "counts": {"sequences": n_seq, "crossrefs": n_xref},
    }
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest["counts"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    print(json.dumps(stage(a.directory, a.fetch)), flush=True)
