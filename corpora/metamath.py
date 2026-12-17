"""Stage Metamath set.mm (CC0 / Public Domain) and emit granular formal-math projections for Laplace.

Parses:
  - $t latexdef blocks      -> notation.tsv     (Metamath symbol -> LaTeX notation)
  - $a / $p assertions      -> assertions.tsv   (label, kind, typecode, statement, section, description)
  - $e essential hypotheses -> hypotheses.tsv   (assertion label -> hypothesis label & statement)
  - $p proof references     -> dependencies.tsv (theorem -> axioms/definitions/lemmas used in its proof)
  - comment attribution     -> authors.tsv, revisers.tsv, shorteners.tsv (Contributed/Revised/Shortened by)
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen

PINNED_COMMIT = "100e92b2bf0034885c3793b07db71c4b377187b0"
SET_MM_URL = f"https://raw.githubusercontent.com/metamath/set.mm/{PINNED_COMMIT}/set.mm"
USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai)"

NOTICE = (
    "Derived from Metamath set.mm (https://github.com/metamath/set.mm), dedicated to the Public Domain "
    "under CC0 1.0 Universal. Verbatim original is kept under originals/set.mm.\n"
    f"Pinned commit: {PINNED_COMMIT}\n{SET_MM_URL}\n"
)

CONTRIB_RE = re.compile(r"\(\s*Contributed by\s+([^,.)]+?)(?:,\s*([^.)]+?))?\.?\s*\)")
REVISED_RE = re.compile(r"\(\s*Revised by\s+([^,.)]+?)(?:,\s*([^.)]+?))?\.?\s*\)")
SHORTENED_RE = re.compile(r"\(\s*Proof shortened by\s+([^,.)]+?)(?:,\s*([^.)]+?))?\.?\s*\)")
LATEXDEF_RE = re.compile(r'latexdef\s+"([^"]+)"\s+as\s+"((?:[^"\\]|\\.|"")*)"', re.S)
SECTION_RE = re.compile(r"^[#*=]{4,}\s*\n\s*([^\n]+)", re.M)


def clean(s: str) -> str:
    return " ".join(s.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def parse_credits(comment: str):
    authors, revisers, shorteners = [], [], []
    for m in CONTRIB_RE.finditer(comment):
        person = clean(m.group(1))
        date = clean(m.group(2) or "")
        if person:
            authors.append((person, date))
    for m in REVISED_RE.finditer(comment):
        person = clean(m.group(1))
        if person:
            revisers.append(person)
    for m in SHORTENED_RE.finditer(comment):
        person = clean(m.group(1))
        if person:
            shorteners.append(person)
    desc = CONTRIB_RE.sub("", comment)
    desc = REVISED_RE.sub("", desc)
    desc = SHORTENED_RE.sub("", desc)
    desc = re.sub(r"\(\s*New usage is discouraged\.?\s*\)", "", desc)
    desc = re.sub(r"\(\s*Proof modification is discouraged\.?\s*\)", "", desc)
    desc = clean(desc)
    return desc, authors, revisers, shorteners


def parse_typesetting(comment: str):
    pairs = []
    for m in LATEXDEF_RE.finditer(comment):
        sym = clean(m.group(1))
        # Metamath splits long latexdef strings with " + "
        raw = m.group(2)
        tex = clean(raw.replace('""', '"'))
        if sym and tex:
            pairs.append((sym, tex))
    return pairs


def extract_proof_deps(proof_tokens: list[str], known_assertions: set[str]) -> list[str]:
    if not proof_tokens:
        return []
    if proof_tokens[0] == "(":
        try:
            close_idx = proof_tokens.index(")")
        except ValueError:
            return []
        refs = proof_tokens[1:close_idx]
    else:
        refs = proof_tokens
    seen = set()
    out = []
    for tok in refs:
        if tok in known_assertions and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def classify_assertion(kw: str, label: str, typecode: str) -> str:
    if kw == "$p":
        return "theorem"
    if typecode != "|-":
        return "syntax"
    if label.startswith("df-"):
        return "definition"
    return "axiom"


def parse_set_mm(text: str):
    # Tokenize Metamath cleanly while capturing comments verbatim
    # Comments are delimited by $( ... $) (non-nesting per Metamath spec)
    assertions = []
    hypotheses = []
    dependencies = []
    authors = []
    revisers = []
    shorteners = []
    notation = []

    known_assertions: set[str] = set()
    # Scope stack of essential hypotheses: list of list of (label, stmt)
    e_stack: list[list[tuple[str, str]]] = [[]]
    current_section = ""
    last_comment = ""

    # Split into comments and code chunks
    pos = 0
    n = len(text)
    pending_tokens: list[str] = []

    def process_tokens(tokens: list[str]):
        nonlocal last_comment
        i = 0
        nt = len(tokens)
        while i < nt:
            tok = tokens[i]
            if tok == "${":
                e_stack.append([])
                i += 1
            elif tok == "$}":
                if len(e_stack) > 1:
                    e_stack.pop()
                i += 1
            elif tok in ("$c", "$v", "$d"):
                i += 1
                while i < nt and tokens[i] != "$.":
                    i += 1
                i += 1
            elif tok == "$[":
                i += 1
                while i < nt and tokens[i] != "$]":
                    i += 1
                i += 1
            elif i + 1 < nt and tokens[i + 1] in ("$f", "$e", "$a", "$p"):
                label = tok
                kw = tokens[i + 1]
                i += 2
                stmt_toks = []
                proof_toks = []
                if kw == "$p":
                    while i < nt and tokens[i] != "$=" and tokens[i] != "$.":
                        stmt_toks.append(tokens[i])
                        i += 1
                    if i < nt and tokens[i] == "$=":
                        i += 1
                        while i < nt and tokens[i] != "$.":
                            proof_toks.append(tokens[i])
                            i += 1
                else:
                    while i < nt and tokens[i] != "$.":
                        stmt_toks.append(tokens[i])
                        i += 1
                i += 1  # consume $.
                if not stmt_toks:
                    last_comment = ""
                    continue
                typecode = stmt_toks[0]
                stmt = " ".join(stmt_toks)
                if kw == "$e":
                    e_stack[-1].append((label, stmt))
                    last_comment = ""
                elif kw in ("$a", "$p"):
                    kind = classify_assertion(kw, label, typecode)
                    desc, auths, revs, shorts = parse_credits(last_comment)
                    last_comment = ""
                    assertions.append((label, kind, typecode, stmt, current_section, desc))
                    for scope in e_stack:
                        for h_lbl, h_stmt in scope:
                            hypotheses.append((label, h_lbl, h_stmt))
                    if kw == "$p":
                        for dep in extract_proof_deps(proof_toks, known_assertions):
                            dependencies.append((label, dep))
                    known_assertions.add(label)
                    for person, date in auths:
                        authors.append((label, person, date))
                    for person in revs:
                        revisers.append((label, person))
                    for person in shorts:
                        shorteners.append((label, person))
                else:
                    last_comment = ""
            else:
                i += 1

    while pos < n:
        cstart = text.find("$(", pos)
        if cstart < 0:
            pending_tokens.extend(text[pos:].split())
            process_tokens(pending_tokens)
            pending_tokens.clear()
            break
        if cstart > pos:
            pending_tokens.extend(text[pos:cstart].split())
            # Only flush complete statements ending in $. or ${ or $}
            if pending_tokens and pending_tokens[-1] in ("$.", "${", "$}", "$]"):
                process_tokens(pending_tokens)
                pending_tokens.clear()
        cend = text.find("$)", cstart + 2)
        if cend < 0:
            break
        comment = text[cstart + 2:cend]
        if "$t" in comment[:16]:
            notation.extend(parse_typesetting(comment))
        else:
            sm = SECTION_RE.search(comment)
            if sm:
                cand = clean(sm.group(1)).strip("#*= ")
                if cand and len(cand) <= 160:
                    current_section = cand
            elif not pending_tokens:
                last_comment = comment
        pos = cend + 2

    if pending_tokens:
        process_tokens(pending_tokens)

    return {
        "assertions": assertions,
        "hypotheses": hypotheses,
        "dependencies": dependencies,
        "authors": list(dict.fromkeys(authors)),
        "revisers": list(dict.fromkeys(revisers)),
        "shorteners": list(dict.fromkeys(shorteners)),
        "notation": list(dict.fromkeys(notation)),
    }


def write_tsv(path: Path, header: str, rows):
    cols = header.split()
    tmp = path.with_suffix(path.suffix + ".partial")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write("\t".join(cols) + "\n")
        for row in rows:
            cleaned = [clean(c) for c in row]
            if len(cleaned) != len(cols):
                raise ValueError(f"Column mismatch in {path.name}: {row!r}")
            out.write("\t".join(cleaned) + "\n")
    tmp.replace(path)


def stage(root: Path, fetch: bool = False):
    originals = root / "originals"
    projection = root / "projection"
    originals.mkdir(parents=True, exist_ok=True)
    projection.mkdir(parents=True, exist_ok=True)

    mm_file = originals / "set.mm"
    if fetch or not mm_file.exists():
        print(f"Downloading Metamath set.mm ({PINNED_COMMIT[:12]})...", flush=True)
        req = Request(SET_MM_URL, headers={"User-Agent": USER_AGENT})
        tmp = mm_file.with_suffix(".mm.partial")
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
        tmp.replace(mm_file)
        digest = h.hexdigest()
    else:
        h = hashlib.sha256()
        with mm_file.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        total = mm_file.stat().st_size

    print(f"Parsing set.mm ({total:,} bytes)...", flush=True)
    parsed = parse_set_mm(mm_file.read_text(encoding="ascii", errors="replace"))

    write_tsv(projection / "assertions.tsv", "label kind typecode statement section description", parsed["assertions"])
    write_tsv(projection / "hypotheses.tsv", "label hypothesis_label hypothesis_statement", parsed["hypotheses"])
    write_tsv(projection / "dependencies.tsv", "label uses_label", parsed["dependencies"])
    write_tsv(projection / "authors.tsv", "label author date", parsed["authors"])
    write_tsv(projection / "revisers.tsv", "label reviser", parsed["revisers"])
    write_tsv(projection / "shorteners.tsv", "label shortener", parsed["shorteners"])
    write_tsv(projection / "notation.tsv", "symbol latex", parsed["notation"])

    (root / "NOTICE.txt").write_text(NOTICE, encoding="utf-8", newline="\n")
    manifest = {
        "commit": PINNED_COMMIT,
        "url": SET_MM_URL,
        "sha256": digest,
        "bytes": total,
        "counts": {k: len(v) for k, v in parsed.items()},
    }
    (root / "sources.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest["counts"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--fetch", action="store_true")
    a = p.parse_args()
    print(json.dumps(stage(a.directory, a.fetch)), flush=True)
