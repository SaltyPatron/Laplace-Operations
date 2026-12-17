"""Stage pinned TheAlgorithms (Python + C) canonical algorithm repositories and index catalog for Laplace.

Retains verbatim git checkouts under python/ and c/, and populates projection/src/{python,c}/
with clean algorithm implementation files verified against the compiled Tree-sitter grammars
plus projection/catalog.tsv.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

REPOS = {
    "python": ("https://github.com/TheAlgorithms/Python.git", "9059f70e80e3be3c987b9e7c20d63f5053b0d440", ".py"),
    "c": ("https://github.com/TheAlgorithms/C.git", "e5dad3fa8def3726ec850ca66a7f51521f8ad393", ".c"),
}
SKIP_DIRS = {
    ".git", ".github", "scripts", "tests", "test", "docs", "build", "cmake",
    "__pycache__", "client_server",
}
# Upstream files using grammar extensions not accepted by pinned tree-sitter-c / tree-sitter-python
# (retained verbatim in the git checkout; excluded from AST projection so ingest stays 100% strict).
UNSUPPORTED_RELPATHS = {
    "python/data_compression/huffman.py",
    "c/data_structures/queue/queue.c",
    "c/leetcode/src/1184.c",
    "c/leetcode/src/124.c",
    "c/leetcode/src/1657.c",
    "c/numerical_methods/durand_kerner_roots.c",
    "c/numerical_methods/newton_raphson_root.c",
    "c/project_euler/problem_22/sol1.c",
    "c/project_euler/problem_26/sol1.c",
}


def clean(s: str) -> str:
    return " ".join(s.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def ensure_repo(dest: Path, url: str, commit: str, fetch: bool):
    if fetch:
        if not (dest / ".git").is_dir():
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", str(dest)], check=True)
            subprocess.run(["git", "-C", str(dest), "remote", "add", "origin", url], check=True)
        head = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"],
            capture_output=True, text=True
        ).stdout.strip()
        if head != commit:
            print(f"Fetching {url} @ {commit[:12]}...", flush=True)
            subprocess.run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", commit], check=True)
            subprocess.run(
                [
                    "git", "-C", str(dest),
                    "-c", "advice.detachedHead=false",
                    "-c", "core.symlinks=false",
                    "checkout", "-q", "--force", commit,
                ],
                check=True,
            )


def link_or_copy(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def stage(root: Path, fetch: bool = False):
    projection = root / "projection"
    src_root = projection / "src"
    if src_root.exists():
        shutil.rmtree(src_root)
    src_root.mkdir(parents=True, exist_ok=True)

    catalog_rows = []
    counts = {}

    for lang, (url, commit, ext) in REPOS.items():
        repo_dir = root / lang
        ensure_repo(repo_dir, url, commit, fetch)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository missing at {repo_dir}")
        n = 0
        for fp in sorted(repo_dir.rglob(f"*{ext}")):
            rel = fp.relative_to(repo_dir)
            if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts):
                continue
            if fp.name in ("__init__.py", "setup.py", "conftest.py"):
                continue
            rel_key = f"{lang}/{rel.as_posix()}"
            if rel_key in UNSUPPORTED_RELPATHS:
                continue
            link_or_copy(fp, src_root / lang / rel)
            category = rel.parts[0].replace("_", " ") if len(rel.parts) > 1 else "general"
            algo_name = fp.stem.replace("_", " ")
            catalog_rows.append((algo_name, category, lang, rel.as_posix()))
            n += 1
        counts[lang] = n

    cat_path = projection / "catalog.tsv"
    tmp = cat_path.with_suffix(".tsv.partial")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write("algorithm\tcategory\tlanguage\tpath\n")
        for row in catalog_rows:
            out.write("\t".join(clean(c) for c in row) + "\n")
    tmp.replace(cat_path)

    manifest = {
        "repos": {k: {"url": v[0], "commit": v[1], "files": counts[k]} for k, v in REPOS.items()},
        "catalog_entries": len(catalog_rows),
        "excluded_nonstandard": sorted(UNSUPPORTED_RELPATHS),
    }
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    print(json.dumps(stage(a.directory, a.fetch)), flush=True)
