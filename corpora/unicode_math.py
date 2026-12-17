"""Stage Unicode TR #25 MathClassEx.txt and unicode-math-table.tex with granular crosswalk projections for Laplace."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

MATHCLASS_URL = "https://www.unicode.org/Public/math/latest/MathClassEx.txt"
UNICODE_MATH_URL = "https://raw.githubusercontent.com/wspr/unicode-math/master/unicode-math-table.tex"
USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai)"

CLASS_NAMES = {
    "N": "Normal",
    "A": "Alphabetic",
    "B": "Binary",
    "C": "Closing",
    "D": "Diacritic",
    "F": "Fence",
    "G": "Glyph_Part",
    "L": "Large",
    "O": "Opening",
    "P": "Punctuation",
    "R": "Relation",
    "S": "Space",
    "U": "Unary",
    "V": "Vary",
    "X": "Special",
}

NOTICE = (
    "Derived from Unicode Technical Report #25 (MathClassEx.txt, Unicode License v3) and "
    "unicode-math (unicode-math-table.tex, LPPL 1.3c). Verbatim originals are kept under originals/.\n"
    f"{MATHCLASS_URL}\n{UNICODE_MATH_URL}\n"
)


def fetch_file(url: str, dest: Path, fetch: bool) -> bytes:
    if fetch or not dest.exists():
        req = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=30) as resp:
            data = resp.read()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".partial")
        tmp.write_bytes(data)
        tmp.replace(dest)
        return data
    return dest.read_bytes()


def clean(s: str) -> str:
    return " ".join(s.replace("\t", " ").split())


def parse_mathclass(text: str):
    classes = []
    mathml = []
    aliases = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        comment = ""
        if "#" in line:
            line, comment = line.split("#", 1)
            comment = comment.strip()
        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 2:
            continue
        cp_spec = parts[0]
        mclass = parts[1]
        if mclass not in CLASS_NAMES:
            continue
        entities = parts[2].split() if len(parts) > 2 and parts[2] else []
        extra = parts[4] if len(parts) > 4 else ""

        gc, uname = "", ""
        cm = re.match(r"^([A-Za-z]{2})\s+\([^)]*\)\s*(.*)$", comment)
        if cm:
            gc, uname = cm.group(1), clean(cm.group(2))
        elif comment:
            uname = clean(comment)

        if ".." in cp_spec:
            lo_s, hi_s = cp_spec.split("..", 1)
            cps = range(int(lo_s, 16), int(hi_s, 16) + 1)
        else:
            cps = (int(cp_spec, 16),)

        for cp in cps:
            if cp < 0x20 or (0xD800 <= cp <= 0xDFFF) or cp > 0x10FFFF:
                continue
            ch = chr(cp)
            cp_hex = f"U+{cp:04X}"
            classes.append((ch, cp_hex, mclass, CLASS_NAMES[mclass], gc, uname))
            for ent in entities:
                ent_clean = clean(ent)
                if ent_clean:
                    mathml.append((ch, ent_clean))
            for tok in extra.split():
                if tok.startswith("/") and len(tok) > 1 and tok[1:].isalpha():
                    aliases.append((ch, "\\" + tok[1:]))
    return classes, mathml, aliases


def parse_unicode_math_table(text: str):
    rows = []
    pat = re.compile(
        r'^\\UnicodeMathSymbol\{"([0-9A-Fa-f]+)\}\{\s*(\\[A-Za-z@]+)\s*\}\{\s*(\\[A-Za-z]+)\s*\}\{(.*)\}%?$'
    )
    for raw in text.splitlines():
        m = pat.match(raw.strip())
        if not m:
            continue
        cp = int(m.group(1), 16)
        if cp < 0x20 or (0xD800 <= cp <= 0xDFFF) or cp > 0x10FFFF:
            continue
        ch = chr(cp)
        cmd = m.group(2).strip()
        tex_cls = m.group(3).strip()
        desc = clean(m.group(4))
        rows.append((ch, cmd, tex_cls, desc))
    return rows


def write_tsv(path: Path, header: str, rows):
    cols = header.split()
    tmp = path.with_suffix(path.suffix + ".partial")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write("\t".join(cols) + "\n")
        for row in rows:
            if len(row) != len(cols) or any(set(f) & set("\t\r\n") for f in row):
                raise ValueError(f"Bad TSV row for {path.name}: {row!r}")
            out.write("\t".join(row) + "\n")
    tmp.replace(path)


def stage(root: Path, fetch: bool = False):
    originals = root / "originals"
    projection = root / "projection"
    originals.mkdir(parents=True, exist_ok=True)
    projection.mkdir(parents=True, exist_ok=True)

    mc_bytes = fetch_file(MATHCLASS_URL, originals / "MathClassEx.txt", fetch)
    um_bytes = fetch_file(UNICODE_MATH_URL, originals / "unicode-math-table.tex", fetch)

    classes, mathml, aliases = parse_mathclass(mc_bytes.decode("utf-8"))
    latex_cmds = parse_unicode_math_table(um_bytes.decode("utf-8"))

    # Deduplicate exact rows deterministically while preserving order
    classes = list(dict.fromkeys(classes))
    mathml = list(dict.fromkeys(mathml))
    latex_cmds = list(dict.fromkeys(latex_cmds))
    seen_cmd_pairs = {(ch, cmd) for ch, cmd, _, _ in latex_cmds}
    aliases = [pair for pair in dict.fromkeys(aliases) if pair not in seen_cmd_pairs]

    write_tsv(projection / "classes.tsv", "symbol codepoint math_class math_class_name general_category unicode_name", classes)
    write_tsv(projection / "mathml_entities.tsv", "symbol entity", mathml)
    write_tsv(projection / "latex_commands.tsv", "symbol command tex_class description", latex_cmds)
    write_tsv(projection / "tex_aliases.tsv", "symbol command", aliases)

    manifest = {
        "MathClassEx.txt": {
            "url": MATHCLASS_URL,
            "sha256": hashlib.sha256(mc_bytes).hexdigest(),
            "bytes": len(mc_bytes),
        },
        "unicode-math-table.tex": {
            "url": UNICODE_MATH_URL,
            "sha256": hashlib.sha256(um_bytes).hexdigest(),
            "bytes": len(um_bytes),
        },
    }
    (root / "NOTICE.txt").write_text(NOTICE, encoding="utf-8", newline="\n")
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {
        "classes": len(classes),
        "mathml_entities": len(mathml),
        "latex_commands": len(latex_cmds),
        "tex_aliases": len(aliases),
        "bytes": len(mc_bytes) + len(um_bytes),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    print(json.dumps(stage(a.directory, a.fetch)))
