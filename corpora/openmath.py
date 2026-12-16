"""Stage original OpenMath dictionaries and deterministic, attributed TSV projections for Laplace."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import urlopen
import xml.etree.ElementTree as ET

BASE = "http://www.openmath.org/cd"
NS = "{http://www.openmath.org/OpenMathCD}"
OM = "{http://www.openmath.org/OpenMath}"
NOTICE = ("Derived from OpenMath, this is a Laplace projection, not an original OpenMath document. "
          "Original sources and OpenMath license terms in the accompanying .ocd files apply.")


def field(node, name):
    return " ".join(node.findtext(NS + name, "").split())


def stage(root, fetch=False, *, dictionaries_only=False):
    originals = root / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    symbols, examples, uses, manifest = [], [], [], {}
    pinned = Path(__file__).with_suffix(".sha256").read_text(encoding="ascii").splitlines()
    for line in pinned:
        digest, filename = line.split("  ")
        name = filename.removesuffix(".ocd")
        if not name.isalnum() or filename != name + ".ocd" or name in manifest:
            raise ValueError(f"Invalid dictionary in manifest: {filename}")
        file = originals / filename
        url = f"https://openmath.org/cd/{file.name}"
        if fetch and not file.exists():
            with urlopen(url, timeout=30) as response:
                if not response.geturl().startswith("https://openmath.org/"):
                    raise ValueError("Unexpected dictionary origin")
                data = response.read(1024 * 1024 + 1)
        else:
            data = file.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Dictionary checksum mismatch for {file}")
        cd = ET.fromstring(data)
        if (cd.tag != NS + "CD" or field(cd, "CDName") != name
                or field(cd, "CDBase") != BASE or field(cd, "CDStatus") != "official"
                or not cd.findall(NS + "CDDefinition")):
            raise ValueError(f"Unexpected dictionary identity {url}")
        if not file.exists():
            file.write_bytes(data)
        version = field(cd, "CDVersion") + "." + field(cd, "CDRevision")
        manifest[name] = dict(url=url, version=version, status=field(cd, "CDStatus"),
                              sha256=digest, size=len(data))
        for definition in cd.findall(NS + "CDDefinition"):
            symbol = field(definition, "Name")
            key = f"{BASE}/{name}#{symbol}"
            description = field(definition, "Description")
            if not symbol or not description:
                raise ValueError(key)
            symbols.append((key, name, symbol, field(definition, "Role"), description, url, version))
            for node in definition:
                kind = node.tag.removeprefix(NS)
                if kind not in {"Example", "CMP", "FMP"}:
                    continue
                # Keep repeated occurrences, including formal dependencies on symbols outside the selection.
                text = " ".join(ET.tostring(node, encoding="unicode").split())
                examples.append((key, kind, text))
                for item in node.iter(OM + "OMS"):
                    if item.get("cdbase", BASE) != BASE:
                        raise ValueError("Unexpected symbol base")
                    target = f"{BASE}/{item.attrib['cd']}#{item.attrib['name']}"
                    uses.append((text, target))
    known = {r[0] for r in symbols}
    if len(known) != len(symbols):
        raise ValueError("Duplicate dictionary symbol")
    projection = root / "projection"
    projection.mkdir(exist_ok=True)

    def write(path, header, rows):
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(header.replace(" ", "\t") + "\n")
            for row in rows:
                if len(row) != len(header.split()) or any(set(f) & set("\t\r\n") for f in row):
                    raise ValueError(row)
                stream.write("\t".join(row) + "\n")

    write(projection / "symbols.tsv", "id dictionary symbol role description original version", symbols)
    write(projection / "properties.tsv", "id statement", [(a, c) for a, _, c in examples])
    write(projection / "kinds.tsv", "statement kind", [(c, b) for _, b, c in examples])
    write(projection / "uses.tsv", "statement symbol", uses)
    (root / "NOTICE.txt").write_text(NOTICE + "\n" + "\n".join(d["url"] for d in manifest.values())
                                     + "\n", encoding="utf-8", newline="\n")
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    notation = Path(__file__).with_name("notation.tsv").read_text(encoding="utf-8").splitlines()
    bindings = [line.split("\t") for line in notation[1:]]
    if (notation[0] != "id\tnotation" or not bindings or
            any(len(row) != 2 or row[0] not in known or not row[1] for row in bindings)):
        raise ValueError("Invalid or unsupported OpenMath binding")
    if not dictionaries_only:
        local = root.parent / "LaTeX-Math"
        local.mkdir(exist_ok=True)
        write(local / "notation.tsv", "id notation", bindings)
    return dict(dictionaries=len(manifest), bytes=sum(d["size"] for d in manifest.values()),
                symbols=len(symbols), properties=len(examples), references=len(uses),
                external_symbols=len({s for _, s in uses} - known))


if __name__ == "__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("directory", type=Path)
    arg.add_argument("--fetch", action="store_true", help="Fetch missing .ocd originals from openmath.org")
    arg.add_argument("--dictionaries-only", action="store_true")
    args = arg.parse_args()
    print(json.dumps(stage(args.directory, args.fetch, dictionaries_only=args.dictionaries_only)))
