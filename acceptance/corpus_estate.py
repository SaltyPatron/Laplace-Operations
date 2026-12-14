"""Read-only inventory of installed recipes, offline source receipts and model shards."""
from collections import Counter
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import sys

from installed_parity import linux, linux_files

MODEL_ARCHIVES = [Path("/archive/Models/hub"), Path("/backup/Models/hub")]
HISTORY = [Path(p) for p in ("/archive", "/backup", "/vault/archive", "/vault/workload_backup",
           "/vault/backup-backup", "/vault/data-archive", "/vault/AI_Sabotage", "/vault/Inbox",
           "/vault/E/Repositories", "/vault/ahart/Downloads", "/vault/ahart/scripts", "/repos/work/archives")]
IGNORE = {".git", ".venv", ".ssh", ".aws", ".gnupg", ".cache", "secrets", "node_modules", "obj",
          "packages", "Laplace-Refactor", "WindowsApps", "Program Files", "venv", "vendor", "lost+found",
          "TreeSitter", "code-corpus", "code-authority", "blobs", "minecraft", "VMs", "postgres", "WpSystem"}
INTEREST = re.compile(r"corpu[s]|seed|acqui|ingest|laplace|download|model|dataset|tatoeba|wordnet|lexical|"
                      r"ucd|wiktionary|subtitle|refresh|conceptnet|unicode|semlink|propbank|treebank|"
                      r"verbnet|framenet|geonames|iso.?639|syzygy|gutenberg|huggingface|^omw", re.I)
ARTIFACT = re.compile(r"\.(log|out|sh|ps1|py|cmd|ipynb|rc)$|(?:receipt|moved|manifest|inventory|download|"
                      r"staging|acquisition|audit|bench|verify).*(?:tsv|csv|json|sha256|txt)$", re.I)


def model_index(path, base):
    files = set(json.loads(path.read_text())["weight_map"].values())
    missing, size = [], 0
    for name in sorted(files):
        candidate = path.parent / name
        if not candidate.resolve().is_relative_to(base.resolve()) or not candidate.is_file():
            missing.append(name)
        elif not candidate.stat().st_size:
            missing.append(name)
        else:
            size += candidate.stat().st_size
    return dict(index=str(path), referenced=len(files), missing=missing, present_bytes=size)


def recipes(root, data, models):
    result = {}
    for spec in sorted(root.glob("*/source")):
        lines = spec.read_text().splitlines()
        patterns = [line.split(" ", 1)[1] for line in lines if line.startswith("root ")]
        roots = []
        for pattern in patterns:
            for var, directory in (("$LAPLACE_DATA/", data), ("$LAPLACE_MODELS/", models)):
                if pattern.startswith(var) and ".." not in Path(pattern[len(var):]).parts:
                    roots.extend(str(item) for item in sorted(directory.glob(pattern[len(var):])))
        result[spec.parent.name] = dict(patterns=patterns, present=roots,
            held=[line[5:] for line in lines if line.startswith("held ")])
    return result


def scan():
    config = linux("hart-server")
    data = Path(config["data"])
    model_roots = [Path(config["models"]), *MODEL_ARCHIVES]
    failures, artifacts, models, incomplete, singles, folders = [], [], [], [], [], []
    def error(e):
        failures.append([e.filename, e.errno])
    for root in [data, *model_roots, *HISTORY]:
        for directory, dirs, files in os.walk(root, onerror=error):
            path = Path(directory)
            depth = len(path.relative_to(root).parts)
            dirs[:] = sorted(d for d in dirs if d not in IGNORE and not d.startswith("Laplace-Refactor")
                             and not (path / d).is_symlink() and path / d not in model_roots)
            if root in HISTORY and depth >= 8:
                dirs.clear()
            if root == data and depth >= 5:
                dirs.clear()
            if root in model_roots and depth >= 6:
                dirs.clear()
            if depth == 0 and root in [data, *model_roots]:
                folders.extend(str(path / d) for d in sorted(os.listdir(path)) if (path / d).is_dir())
            if root in model_roots and (path / "blobs").is_dir():
                incomplete.extend(str(p) for p in (path / "blobs").glob("*.incomplete"))
            for name in sorted(files):
                file = path / name
                if root in model_roots and name.endswith((".safetensors.index.json", ".bin.index.json")):
                    try:
                        models.append(model_index(file, root))
                    except (OSError, ValueError, KeyError) as exc:
                        failures.append([str(file), type(exc).__name__])
                if root in model_roots and name.endswith((".gguf", ".safetensors")) and not re.search(r"-\d+-of-\d+", name):
                    singles.append(str(file))
                if ARTIFACT.search(name) and (root == data or INTEREST.search(str(file))):
                    artifacts.append(str(file))
    receipts = data / ".refresh-20260903"
    evidence = {}
    for name, column in [("MOVED-20261010.tsv", "note"), ("REFRESH_RECEIPT.tsv", "state")]:
        if (receipts / name).is_file():
            with (receipts / name).open() as stream:
                evidence[name] = Counter(row[column] for row in csv.DictReader(stream, delimiter="\t"))
    return dict(observed_utc=datetime.now(timezone.utc).isoformat(), host=socket.gethostname(),
                revisions=config["revisions"], installed=recipes(config["share"] / "recipes", data, model_roots[0]),
                roots=folders,
                indexes=models, standalone=singles, incomplete=incomplete, artifacts=artifacts,
                receipts=evidence, errors=failures)


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        if socket.gethostname().split(".")[0] != "hart-server":
            raise SystemExit("Unexpected inventory target")
        print(json.dumps(scan(), indent=2))
    elif not sys.argv[1:]:
        ops = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(ops / "installation"))
        from linux_job import execute, package
        script = "acceptance/corpus_estate.py"
        sys.exit(execute("hart-server", package("Laplace-Operations", ops, [script, *linux_files("hart-server")]),
                         ["ionice", "-c", "3", "nice", "-n", "19", "python3", "-B", script, "--worker"],
                         capture=False, timeout=None).returncode)
    else:
        raise SystemExit(__doc__)
