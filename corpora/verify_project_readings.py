"""Check actual package roles and ordered PDF page identities before admission."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import tomllib

from riemann_roots import manifest


def native(command, *arguments):
    run = subprocess.run([*command, "ingest", "--no-load", "--trunks", "-j", "4", *arguments],
                         encoding="utf8", capture_output=True)
    log = run.stderr + run.stdout
    if run.returncode or "mismatched 0" not in log or "unresolved obligations: 0 " not in log:
        raise ValueError(f"{run.stderr[-1200:]}\n{run.stdout[-400:]}")
    trunks = {}
    for key, name in re.findall(r"^  trunk ([0-9a-f]{32})  (.+)$", log, re.M):
        if Path(name) in trunks:
            raise ValueError(f"Duplicate file {name}")
        trunks[Path(name)] = key
    return trunks, run.stdout, run.stderr


def lake(command, source, path):
    roots, output, _ = native(command, "--claims-tsv", "-s", source, path)
    fields = {"name": "resolved package", "url": "package repository", "rev": "resolved revision",
              "inputRev": "requested revision", "scope": "package scope", "type": "package source type",
              "configFile": "package configuration", "inherited": "inherited dependency",
              "manifestFile": "package manifest", "subDir": "package subdirectory"}
    packages = json.loads(path.read_text(encoding="utf8"))["packages"]
    expected = Counter(tuple(sorted((fields[k], str(v).lower() if isinstance(v, bool) else v)
                                    for k, v in p.items() if v is not None and v != "")) for p in packages)
    grouped = defaultdict(list)
    for row in output.splitlines():
        if row.startswith("claim\t"):
            _, _, _, subject, relation, value = row.split("\t")
            grouped[subject].append((relation, value))
    observed = Counter(tuple(sorted(vals)) for vals in grouped.values())
    if expected != observed:
        raise ValueError(f"Missing {(expected-observed).most_common(1)}, extra {(observed-expected).most_common(1)}")
    return dict(root=roots[path], packages=len(grouped), roles=sum(map(len, grouped.values())))


def project(command, source, path):
    roots, output, _ = native(command, "--claims-tsv", "-s", source, path)
    settings = tomllib.loads(path.read_text(encoding="utf8"))
    expected = [("project name", settings["name"]), ("source directory", settings["srcDir"])]
    expected.extend(("default build target", target) for target in settings["defaultTargets"])
    expected.extend(("Lean argument", arg) for arg in settings["moreLeanArgs"])

    def options(values, prefix=""):
        for key, value in values.items():
            if isinstance(value, dict):
                yield from options(value, prefix + key + ".")
            else:
                yield "option name", prefix + key
                yield "option value", str(value).lower()

    expected.extend(options(settings["leanOptions"]))
    for library in settings["lean_lib"]:
        expected.append(("Lean library", library["name"]))
        for field, relation in (("roots", "library root"), ("globs", "library glob")):
            expected.extend((relation, value) for value in library.get(field, ()))
    resolutions = json.loads(path.with_name("lake-manifest.json").read_bytes())["packages"]
    for requirement in settings["require"]:
        expected.extend([("required package", requirement["name"]), ("package repository", requirement["git"]),
                         ("requested revision", requirement["rev"])])
        pin, = [item for item in resolutions if item["name"] == requirement["name"]]
        if pin["inputRev"] != requirement["rev"]:
            raise ValueError("Requested revision differs between the project and its manifest")
    observed = [tuple(row.split("\t")[4:]) for row in output.splitlines() if row.startswith("claim\t")]
    if Counter(observed) != Counter(expected):
        raise ValueError(f"TOML discrepancy {Counter(expected)-Counter(observed)} / {Counter(observed)-Counter(expected)}")
    return dict(root=roots[path], roles=len(observed), libraries=len(settings["lean_lib"]))


def pdf(command, source, path):
    import pypdfium2
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        pages = []
        with pypdfium2.PdfDocument(path) as document:
            for i, page in enumerate(document):
                with closing(page.get_textpage()) as text:
                    content = text.get_text_range(0, text.count_chars())
                    # The range API emits a noncharacter for discretionary
                    # hyphens. Confirm its role before comparing plain text.
                    for index, char in enumerate(content):
                        if char == "\ufffe" and pypdfium2.raw.FPDFText_IsHyphen(text, index) != 1:
                            raise ValueError(f"Unclassified noncharacter on page {i+1} at {index}")
                    content = content.replace("\ufffe", "\u00ad")
                pages.append(directory / f"{i+1}.txt")
                pages[-1].write_bytes(content.encode("utf8"))
        controls, _, _ = native(command, directory)
        if set(controls) != set(pages):
            raise ValueError("Missing PDF page controls")
        ordered = [controls[p] for p in pages]

    roots, output, messages = native(command, "--entities", "-s", source, path)
    verified = f"{len(ordered)} PDF text pages," in messages and f"{path.stat().st_size} original bytes verified" in messages
    if not verified:
        raise ValueError(messages[-600:])
    rows = [row for row in output.splitlines() if row.startswith("path\t" + roots[path] + "\t")]
    row, = rows
    actual = []
    for item in row.split("\t")[3:]:
        child, repetitions = item.split("*")
        actual.extend([child] * int(repetitions))
    if actual != ordered:
        raise ValueError(f"Unexpected page identities for {path.name}: "
                         f"{[i+1 for i,(a,b) in enumerate(zip(actual,ordered)) if a!=b][:10]}, "
                         f"{len(actual)} vs {len(ordered)} pages")
    return dict(root=roots[path], pages=len(actual), bytes=path.stat().st_size,
                warnings=[s.split(path.name)[-1].strip() for s in messages.splitlines() if "font map fallback" in s])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    command = [args.engine] + (["--config", args.config] if args.config else [])
    results = {}
    for source in ("alpoge-rh-2026", "openai-erh-2026"):
        root, paths = manifest(args.data.resolve(), source)
        results[source] = {}
        for name, sha in paths.items():
            path = root / name
            if path.name not in {"lake-manifest.json", "lakefile.toml"} and path.suffix != ".pdf":
                continue
            if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                raise ValueError(f"Input checksum mismatch for {path}")
            record = {".pdf": pdf, ".toml": project, ".json": lake}[path.suffix](command, source, path)
            results[source][name] = dict(sha256=sha, **record)
            print(source, path.name, record)
        if len(results[source]) != 2 + int((root / "lean/lakefile.toml").is_file()):
            raise ValueError(f"Unexpected project inventory for {source}")
    args.output.write_text(json.dumps(results, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
