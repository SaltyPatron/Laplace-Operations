"""Stage pinned Mathlib4 Lean 4 formal mathematics library and extract structured module author credit."""
import argparse
import json
from pathlib import Path
import re
import subprocess

REPO_URL = "https://github.com/leanprover-community/mathlib4.git"
# Matches the exact Mathlib4 revision pinned by OpenAI ERH (erh-2026-12-12/lean/lake-manifest.json).
PINNED_COMMIT = "d13f23b723b8a846827a245b89c10fc7d3f11612"
AUTHORS_RE = re.compile(r"^Authors?\s*:\s*(.+)$", re.M)


def clean(s: str) -> str:
    return " ".join(s.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def extract_module_authors(repo_dir: Path) -> list[tuple[str, str]]:
    rows = []
    mathlib_dir = repo_dir / "Mathlib"
    if not mathlib_dir.is_dir():
        return rows
    for lean_file in sorted(mathlib_dir.rglob("*.lean")):
        rel = lean_file.relative_to(repo_dir).with_suffix("")
        module = ".".join(rel.parts)
        try:
            head = lean_file.read_text(encoding="utf-8", errors="replace")[:2048]
        except OSError:
            continue
        m = AUTHORS_RE.search(head)
        if not m:
            continue
        raw_authors = m.group(1).strip().rstrip(".")
        for part in re.split(r",|\band\b", raw_authors):
            author = clean(part)
            if author and len(author) <= 120:
                rows.append((module, author))
    return rows


def stage(root: Path, fetch: bool = False):
    repo_dir = root / "repo"
    projection = root / "projection"
    projection.mkdir(parents=True, exist_ok=True)

    if fetch:
        if not (repo_dir / ".git").is_dir():
            repo_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
            subprocess.run(["git", "-C", str(repo_dir), "remote", "add", "origin", REPO_URL], check=True)
        head = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True, text=True
        ).stdout.strip()
        if head != PINNED_COMMIT:
            print(f"Fetching pinned Mathlib4 commit {PINNED_COMMIT[:12]}...", flush=True)
            subprocess.run(["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", PINNED_COMMIT], check=True)
            subprocess.run(
                [
                    "git", "-C", str(repo_dir),
                    "-c", "advice.detachedHead=false",
                    "-c", "core.symlinks=false",
                    "checkout", "-q", "--force", PINNED_COMMIT,
                ],
                check=True,
            )

    if not (repo_dir / "Mathlib").is_dir():
        raise FileNotFoundError(f"Mathlib4 checkout not found at {repo_dir}")

    lean_count = sum(1 for _ in (repo_dir / "Mathlib").rglob("*.lean"))
    author_rows = extract_module_authors(repo_dir)
    authors_path = projection / "authors.tsv"
    tmp = authors_path.with_suffix(".tsv.partial")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write("module\tauthor\n")
        for mod, auth in author_rows:
            out.write(f"{mod}\t{auth}\n")
    tmp.replace(authors_path)

    manifest = {
        "url": REPO_URL,
        "commit": PINNED_COMMIT,
        "lean_files": lean_count,
        "author_credits": len(author_rows),
    }
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    print(json.dumps(stage(a.directory, a.fetch)), flush=True)
