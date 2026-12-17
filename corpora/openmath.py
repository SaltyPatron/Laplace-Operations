"""Stage all Official OpenMath Content Dictionaries and granular attributed projections for Laplace."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai)"

BASE = "http://www.openmath.org/cd"
NS = "{http://www.openmath.org/OpenMathCD}"
OM = "{http://www.openmath.org/OpenMath}"
NOTICE = ("Derived from OpenMath, this is a Laplace projection, not an original OpenMath document. "
          "Original sources and OpenMath license terms in the accompanying .ocd files apply.")


def field(node, name):
    return " ".join(node.findtext(NS + name, "").split())


def plain_text(node):
    return " ".join("".join(node.itertext()).split())


def render_om(node, default_base=BASE):
    """Render an OpenMath XML AST node into a clean deterministic prefix expression."""
    tag = node.tag.removeprefix(OM)
    base = node.get("cdbase", default_base)
    if tag == "OMOBJ":
        children = list(node)
        return render_om(children[0], base) if children else ""
    if tag == "OMS":
        return f"{node.attrib['cd']}#{node.attrib['name']}"
    if tag == "OMV":
        return node.attrib["name"]
    if tag == "OMI":
        return " ".join((node.text or "").split())
    if tag == "OMF":
        return node.get("dec") or node.get("hex") or ""
    if tag == "OMSTR":
        return json.dumps(" ".join((node.text or "").split()), ensure_ascii=False)
    if tag == "OMA":
        parts = [render_om(c, base) for c in node]
        if not parts:
            return "()"
        return f"{parts[0]}({', '.join(parts[1:])})"
    if tag == "OMBIND":
        children = list(node)
        if len(children) == 3:
            binder = render_om(children[0], base)
            bvars = ", ".join(render_om(v, base) for v in children[1])
            body = render_om(children[2], base)
            return f"{binder}[{bvars}]({body})"
        return "(" + " ".join(render_om(c, base) for c in children) + ")"
    if tag == "OMBVAR":
        return ", ".join(render_om(c, base) for c in node)
    if tag == "OMATTR":
        children = list(node)
        if len(children) == 2:
            pairs = list(children[0])
            attrs = ", ".join(
                f"{render_om(pairs[i], base)}={render_om(pairs[i + 1], base)}"
                for i in range(0, len(pairs) - 1, 2)
            )
            return f"{render_om(children[1], base)}[{attrs}]"
        return " ".join(render_om(c, base) for c in children)
    if tag == "OME":
        parts = [render_om(c, base) for c in node]
        return f"error({', '.join(parts)})"
    return plain_text(node)


def om_head_symbol(node, default_base=BASE):
    """Return the canonical OpenMath URI of the top-level operator of an OMOBJ."""
    tag = node.tag.removeprefix(OM)
    base = node.get("cdbase", default_base)
    if tag == "OMOBJ":
        children = list(node)
        return om_head_symbol(children[0], base) if children else ""
    if tag == "OMS":
        return f"{base}/{node.attrib['cd']}#{node.attrib['name']}"
    if tag in ("OMA", "OMBIND") and len(node):
        return om_head_symbol(node[0], base)
    if tag == "OMATTR" and len(node) >= 2:
        return om_head_symbol(node[1], base)
    return ""


def stage(root, fetch=False, *, dictionaries_only=False):
    originals = root / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    dictionaries, symbols, examples, uses = [], [], [], []
    cmps, fmps, fmp_uses, manifest = [], [], [], {}
    pinned = [line for line in Path(__file__).with_suffix(".sha256").read_text(encoding="ascii").splitlines() if line.strip()]
    for line in pinned:
        digest, filename = line.split("  ")
        name = filename.removesuffix(".ocd")
        if not name or not all(c.isalnum() or c == "_" for c in name) or filename != name + ".ocd" or name in manifest:
            raise ValueError(f"Invalid dictionary in manifest: {filename}")
        file = originals / filename
        url = f"https://openmath.org/cd/{file.name}"
        if fetch and not file.exists():
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as response:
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
        cd_desc = field(cd, "Description") or f"OpenMath official content dictionary {name}"
        cd_date = field(cd, "CDDate")
        cd_status = field(cd, "CDStatus")
        dictionaries.append((url, name, cd_desc, version, cd_date, cd_status))
        manifest[name] = dict(url=url, version=version, status=cd_status,
                              date=cd_date, sha256=digest, size=len(data))
        for definition in cd.findall(NS + "CDDefinition"):
            symbol = field(definition, "Name")
            key = f"{BASE}/{name}#{symbol}"
            description = field(definition, "Description")
            if not symbol:
                raise ValueError(key)
            symbols.append((key, name, symbol, field(definition, "Role"), description, url, version))
            for node in definition:
                kind = node.tag.removeprefix(NS)
                if kind not in {"Example", "CMP", "FMP"}:
                    continue
                # Keep repeated occurrences, including formal dependencies on symbols outside the selection.
                text = " ".join(ET.tostring(node, encoding="unicode").split())
                examples.append((key, kind, text))
                sym_refs = []
                for item in node.iter(OM + "OMS"):
                    item_base = item.get("cdbase", BASE)
                    target = f"{item_base}/{item.attrib['cd']}#{item.attrib['name']}"
                    uses.append((text, target))
                    sym_refs.append(target)
                if kind == "CMP":
                    clean = plain_text(node)
                    if clean:
                        cmps.append((key, clean))
                elif kind == "FMP":
                    omobj = node.find(OM + "OMOBJ")
                    if omobj is not None:
                        expr = " ".join(render_om(omobj, BASE).split())
                        head = om_head_symbol(omobj, BASE)
                        if expr:
                            fmps.append((key, head, expr))
                            for target in sym_refs:
                                fmp_uses.append((expr, target))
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

    write(projection / "dictionaries.tsv", "url name description version date status", dictionaries)
    write(projection / "symbols.tsv", "id dictionary symbol role description original version", symbols)
    write(projection / "properties.tsv", "id statement", [(a, c) for a, _, c in examples])
    write(projection / "kinds.tsv", "statement kind", [(c, b) for _, b, c in examples])
    write(projection / "uses.tsv", "statement symbol", uses)
    write(projection / "cmps.tsv", "id statement", cmps)
    write(projection / "fmps.tsv", "id head_symbol expression", fmps)
    write(projection / "fmp_uses.tsv", "expression symbol", fmp_uses)
    (root / "NOTICE.txt").write_text(NOTICE + "\n" + "\n".join(d["url"] for d in manifest.values())
                                     + "\n", encoding="utf-8", newline="\n")
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    notation = Path(__file__).with_name("notation.tsv").read_text(encoding="utf-8").splitlines()
    bindings = [line.split("\t") for line in notation[1:] if line.strip()]
    if (notation[0] != "id\tnotation" or not bindings or
            any(len(row) != 2 or row[0] not in known or not row[1] for row in bindings)):
        raise ValueError("Invalid or unsupported OpenMath binding")
    if not dictionaries_only:
        local = root.parent / "LaTeX-Math"
        local.mkdir(exist_ok=True)
        write(local / "notation.tsv", "id notation", bindings)
    return dict(dictionaries=len(manifest), bytes=sum(d["size"] for d in manifest.values()),
                symbols=len(symbols), properties=len(examples), cmps=len(cmps), fmps=len(fmps),
                references=len(uses), external_symbols=len({s for _, s in uses} - known))


if __name__ == "__main__":
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("directory", type=Path)
    arg.add_argument("--fetch", action="store_true", help="Fetch missing .ocd originals from openmath.org")
    arg.add_argument("--dictionaries-only", action="store_true")
    args = arg.parse_args()
    print(json.dumps(stage(args.directory, args.fetch, dictionaries_only=args.dictionaries_only)))
