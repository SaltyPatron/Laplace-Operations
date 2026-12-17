"""Fetch, slice, and project ID-addressable Wikidata domain cartridges for Laplace.

Supports:
  1. Named cartridges from wikidata_cartridges.json (e.g. --cartridge catalog, --cartridge mathematics)
  2. Arbitrary explicit entity/property lists (--ids Q167 Q187235 P2534 ...)
  3. Online resumable retrieval via Wikidata SPARQL + wbgetentities API (--fetch)
  4. Offline extraction from a local full Wikidata JSONL(.gz) dump (--from-dump)
  5. Offline deterministic re-projection from an existing entities.jsonl

Outputs under <dest>:
  - entities.jsonl   : verbatim canonical Wikidata JSON entities (sorted by P-num, Q-num)
  - qualifiers.tsv   : reified higher-order qualifier triples on [subject, property, value]
  - deprecated.tsv   : explicitly deprecated statements attested with score 0
  - formulas.tex     : (when enabled) LaTeX formula sheet parsed by Laplace's Tree-sitter latex grammar
  - manifest.json    : exact counts, seed breakdown, and SHA-256 digests
  - NOTICE.txt       : Wikidata CC0 1.0 attribution
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
API_ENDPOINT = "https://www.wikidata.org/w/api.php"
USER_AGENT = "LaplaceCorpusBuilder/1.0 (+https://laplace.ai; wikidata-cartridge)"
ID_RE = re.compile(r"^[PQ]\d+$")

NOTICE = (
    "Data derived from Wikidata (https://www.wikidata.org/), available under the "
    "Creative Commons CC0 1.0 Universal Public Domain Dedication.\n"
)


def id_sort_key(eid: str):
    return (0 if eid.startswith("P") else 1 if eid.startswith("Q") else 2, int(eid[1:]) if eid[1:].isdigit() else 0, eid)


def http_json(url: str, *, retries: int = 6, timeout: int = 75, data: bytes | None = None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            wait = min(45.0, 2.0 * (2 ** attempt))
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code not in (429, 500, 502, 503, 504):
                    raise
                ra = exc.headers.get("Retry-After")
                if ra and ra.isdigit():
                    wait = max(wait, float(ra))
            if attempt + 1 == retries:
                raise
            print(f"  retry {attempt + 1}/{retries} after {exc} (sleep {wait:.1f}s)", flush=True)
            time.sleep(wait)


def sparql_ids(query_body: str, label: str, selector_cache: Path | None = None) -> set[str]:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", label)
    cache_file = (selector_cache / f"{safe}.txt") if selector_cache else None
    if cache_file and cache_file.exists():
        ids = {line.strip() for line in cache_file.read_text(encoding="ascii").splitlines() if ID_RE.match(line.strip())}
        print(f"  sparql [{label}]: {len(ids)} IDs (cached)", flush=True)
        return ids
    q = f"SELECT DISTINCT ?s WHERE {{ {query_body} }}"
    payload = urllib.parse.urlencode({"query": q, "format": "json"}).encode("ascii")
    res = http_json(SPARQL_ENDPOINT, data=payload, timeout=90)
    out = set()
    for row in res.get("results", {}).get("bindings", ()):
        uri = row.get("s", {}).get("value", "")
        eid = uri.rsplit("/", 1)[-1]
        if ID_RE.match(eid):
            out.add(eid)
    if cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text("\n".join(sorted(out, key=id_sort_key)) + "\n", encoding="ascii", newline="\n")
    print(f"  sparql [{label}]: {len(out)} IDs", flush=True)
    time.sleep(1.5)
    return out


def fetch_batch(batch: list[str]) -> dict[str, dict]:
    params = urllib.parse.urlencode({
        "action": "wbgetentities",
        "ids": "|".join(batch),
        "format": "json",
    })
    res = http_json(f"{API_ENDPOINT}?{params}", timeout=45)
    entities = {}
    for eid, ent in res.get("entities", {}).items():
        if "missing" in ent:
            continue
        actual = ent.get("id", eid)
        if ID_RE.match(actual):
            entities[actual] = ent
    return entities


def load_cache(cache_path: Path) -> dict[str, dict]:
    cached = {}
    if not cache_path.exists():
        return cached
    with cache_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ent = json.loads(line)
            except json.JSONDecodeError:
                continue
            eid = ent.get("id")
            if eid and ID_RE.match(eid):
                cached[eid] = ent
    return cached


def fetch_missing_entities(wanted: set[str], cached: dict[str, dict], cache_path: Path, jobs: int) -> dict[str, dict]:
    missing = sorted(wanted - cached.keys(), key=id_sort_key)
    if not missing:
        return cached
    batches = [missing[i:i + 50] for i in range(0, len(missing), 50)]
    print(f"  fetching {len(missing)} Wikidata entities in {len(batches)} API batches (workers={jobs})...", flush=True)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with cache_path.open("a", encoding="utf-8", newline="\n") as sink:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = {pool.submit(fetch_batch, b): b for b in batches}
            for fut in as_completed(futures):
                got = fut.result()
                for eid, ent in got.items():
                    cached[eid] = ent
                    sink.write(json.dumps(ent, ensure_ascii=False, separators=(",", ":")) + "\n")
                sink.flush()
                done += 1
                if done % 50 == 0 or done == len(batches):
                    print(f"  fetched {done}/{len(batches)} batches ({len(cached)} total cached)", flush=True)
    return cached


def slice_from_dump(dump_path: Path, wanted: set[str]) -> dict[str, dict]:
    found = {}
    opener = gzip.open if dump_path.suffix == ".gz" else open
    with opener(dump_path, "rt", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip().rstrip(",")
            if not line or line in ("[", "]"):
                continue
            # Fast pre-filter before JSON parse
            m = re.search(r'"id"\s*:\s*"([PQ]\d+)"', line[:160])
            if not m or m.group(1) not in wanted:
                continue
            ent = json.loads(line)
            eid = ent.get("id")
            if eid in wanted:
                found[eid] = ent
    return found


def snak_value_str(snak: dict) -> str | None:
    if snak.get("snaktype") != "value":
        return None
    dv = snak.get("datavalue") or {}
    val = dv.get("value")
    if isinstance(val, dict):
        for k in ("id", "text", "time", "amount"):
            if k in val and isinstance(val[k], str) and val[k]:
                return val[k]
        return None
    if isinstance(val, str) and val:
        return val
    return None


def clean_tsv(s: str) -> str:
    return " ".join(s.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())


def collect_closure_ids(entities: dict[str, dict], closure_props: set[str]) -> set[str]:
    extra = set()
    for ent in entities.values():
        for prop, stmts in (ent.get("claims") or {}).items():
            if ID_RE.match(prop):
                extra.add(prop)
            for st in stmts:
                if st.get("rank") == "deprecated":
                    continue
                ms = st.get("mainsnak") or {}
                if prop in closure_props:
                    dv = (ms.get("datavalue") or {}).get("value")
                    if isinstance(dv, dict) and ID_RE.match(str(dv.get("id", ""))):
                        extra.add(dv["id"])
                for qprop, qsnaks in (st.get("qualifiers") or {}).items():
                    if ID_RE.match(qprop):
                        extra.add(qprop)
                    if qprop in closure_props:
                        for qsnak in qsnaks:
                            qdv = (qsnak.get("datavalue") or {}).get("value")
                            if isinstance(qdv, dict) and ID_RE.match(str(qdv.get("id", ""))):
                                extra.add(qdv["id"])
    return extra


def write_tsv(path: Path, header: list[str], rows: list[tuple[str, ...]]):
    tmp = path.with_suffix(path.suffix + ".partial")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write("\t".join(header) + "\n")
        for row in rows:
            cleaned = [clean_tsv(c) for c in row]
            if any(not c for c in cleaned):
                continue
            out.write("\t".join(cleaned) + "\n")
    tmp.replace(path)


def sanitize_latex_math(tex: str) -> str:
    """Keep formula content clean for LaTeX AST parsing without breaking delimiters."""
    s = " ".join(tex.replace("\r", " ").replace("\n", " ").split())
    # Strip outer $ if a contributor accidentally typed them inside a math snak
    while len(s) >= 2 and s[0] == "$" and s[-1] == "$":
        s = s[1:-1].strip()
    if not s or "$" in s or re.search(r"(?<!\\)%", s):
        return ""
    if "\\end{document}" in s or "\\begin{document}" in s:
        return ""
    # Reject unbalanced curly braces or unmatched parens/brackets trapped inside a single brace group (e.g. {\bigr )})
    brace_depth = 0
    group_paren_stack: list[int] = [0]
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
            group_paren_stack.append(0)
        elif ch == "}":
            if brace_depth == 0 or group_paren_stack[-1] != 0:
                return ""
            brace_depth -= 1
            group_paren_stack.pop()
        elif brace_depth > 0 and ch == "(":
            group_paren_stack[-1] += 1
        elif brace_depth > 0 and ch == ")":
            group_paren_stack[-1] -= 1
        i += 1
    if brace_depth != 0:
        return ""
    return s


def project_cartridge(dest: Path, entities: dict[str, dict], *, emit_formulas: bool, spec_meta: dict, write_entities: bool = True):
    dest.mkdir(parents=True, exist_ok=True)
    ordered_ids = sorted(entities.keys(), key=id_sort_key)

    entities_path = dest / "entities.jsonl"
    if write_entities:
        tmp_ent = entities_path.with_suffix(".jsonl.partial")
        with tmp_ent.open("w", encoding="utf-8", newline="\n") as out:
            for eid in ordered_ids:
                out.write(json.dumps(entities[eid], ensure_ascii=False, separators=(",", ":")) + "\n")
        tmp_ent.replace(entities_path)

    qualifiers: list[tuple[str, str, str, str, str]] = []
    deprecated: list[tuple[str, str, str, str]] = []
    math_blocks: list[tuple[str, str, str, str]] = []  # (qid, label, pid, latex)

    for eid in ordered_ids:
        ent = entities[eid]
        en_label = ((ent.get("labels") or {}).get("en") or {}).get("value", "")
        for prop, stmts in sorted((ent.get("claims") or {}).items(), key=lambda kv: id_sort_key(kv[0])):
            for st in stmts:
                ms = st.get("mainsnak") or {}
                mval = snak_value_str(ms)
                if not mval:
                    continue
                rank = st.get("rank", "normal")
                if rank == "deprecated":
                    deprecated.append((eid, prop, mval, "0"))
                    continue
                if emit_formulas and ms.get("datatype") == "math":
                    formula = sanitize_latex_math(mval)
                    if formula and "$" not in formula:
                        math_blocks.append((eid, clean_tsv(en_label), prop, formula))
                for qprop, qsnaks in sorted((st.get("qualifiers") or {}).items(), key=lambda kv: id_sort_key(kv[0])):
                    for qsnak in qsnaks:
                        qval = snak_value_str(qsnak)
                        if qval:
                            qualifiers.append((eid, prop, mval, qprop, qval))

    qualifiers = list(dict.fromkeys(qualifiers))
    deprecated = list(dict.fromkeys(deprecated))

    qual_path = dest / "qualifiers.tsv"
    dep_path = dest / "deprecated.tsv"
    write_tsv(qual_path, ["subject", "property", "value", "qualifier_property", "qualifier_value"], qualifiers)
    write_tsv(dep_path, ["subject", "property", "value", "score"], deprecated)

    files = [entities_path, qual_path, dep_path]
    if emit_formulas:
        tex_path = dest / "formulas.tex"
        tmp_tex = tex_path.with_suffix(".tex.partial")
        by_qid: dict[str, list[tuple[str, str, str]]] = {}
        for qid, label, pid, formula in math_blocks:
            by_qid.setdefault(qid, []).append((label, pid, formula))
        with tmp_tex.open("w", encoding="utf-8", newline="\n") as out:
            out.write("\\documentclass{article}\n\\begin{document}\n")
            for qid, items in by_qid.items():
                out.write(f"\\section{{{qid}}}\n")
                seen_labels = set()
                for idx, (_, pid, formula) in enumerate(items, 1):
                    lbl = f"{qid}:{pid}" if (qid, pid) not in seen_labels else f"{qid}:{pid}:{idx}"
                    seen_labels.add((qid, pid))
                    out.write(f"\\label{{{lbl}}}\n")
                    out.write(f"\\[{formula}\\]\n")
            out.write("\\end{document}\n")
        tmp_tex.replace(tex_path)
        files.append(tex_path)

    digests = {}
    for fp in files:
        h = hashlib.sha256()
        with fp.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        digests[fp.name] = {"bytes": fp.stat().st_size, "sha256": h.hexdigest()}

    (dest / "NOTICE.txt").write_text(NOTICE, encoding="utf-8", newline="\n")
    manifest = {
        "schema": "laplace.wikidata-cartridge-manifest/v1",
        "spec": spec_meta,
        "counts": {
            "entities": len(ordered_ids),
            "properties": sum(1 for i in ordered_ids if i.startswith("P")),
            "items": sum(1 for i in ordered_ids if i.startswith("Q")),
            "qualifiers": len(qualifiers),
            "deprecated": len(deprecated),
            "math_formulas": len(math_blocks),
        },
        "files": digests,
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path, help="Destination cartridge directory")
    parser.add_argument("--cartridge", help="Named cartridge in wikidata_cartridges.json")
    parser.add_argument("--registry", type=Path, default=Path(__file__).with_name("wikidata_cartridges.json"))
    parser.add_argument("--ids", nargs="*", default=[], help="Explicit Q.../P... IDs to include")
    parser.add_argument("--fetch", action="store_true", help="Fetch seeds and entities online from Wikidata")
    parser.add_argument("--from-dump", type=Path, help="Slice entities offline from a local Wikidata JSONL(.gz) dump")
    parser.add_argument("--closure-hops", type=int, default=None, help="Override 1-hop closure depth (0 or 1)")
    parser.add_argument("--emit-formulas", action="store_true", help="Emit formulas.tex for math-datatype snaks")
    parser.add_argument("--jobs", type=int, default=4, help="Concurrent wbgetentities fetch workers (keep polite <= 6)")
    args = parser.parse_args()

    reg = json.loads(args.registry.read_text(encoding="utf-8"))
    closure_props = set(reg.get("closure_properties", ()))

    if args.cartridge:
        if args.cartridge not in reg["cartridges"]:
            parser.error(f"Unknown cartridge {args.cartridge!r}; available: {sorted(reg['cartridges'])}")
        spec = dict(reg["cartridges"][args.cartridge])
    else:
        if not args.ids and not (args.dest / "entities.jsonl").exists():
            parser.error("Supply --cartridge NAME, --ids Q... P..., or an existing dest/entities.jsonl")
        spec = {
            "description": "Explicit ID selection",
            "emit_formulas": bool(args.emit_formulas),
            "include_all_properties": False,
            "property_selectors": [],
            "class_selectors": [],
            "seed_ids": [],
            "closure_hops": 1,
        }

    emit_formulas = bool(spec.get("emit_formulas") or args.emit_formulas)
    closure_hops = spec.get("closure_hops", 1) if args.closure_hops is None else args.closure_hops
    cache_path = args.dest.parent / ".cache" / "entities.jsonl"

    if not args.fetch and not args.from_dump:
        ent_file = args.dest / "entities.jsonl"
        if not ent_file.exists():
            parser.error(f"{ent_file} does not exist; pass --fetch or --from-dump")
        entities = load_cache(ent_file)
        manifest = project_cartridge(args.dest, entities, emit_formulas=emit_formulas, spec_meta=spec, write_entities=False)
        print(json.dumps(manifest["counts"]))
        return

    seeds: set[str] = set()
    for eid in list(spec.get("seed_ids", ())) + list(args.ids):
        if not ID_RE.match(eid):
            parser.error(f"Invalid Wikidata ID: {eid!r}")
        seeds.add(eid)

    if args.fetch:
        sel_cache = args.dest.parent / ".cache" / "selectors"
        if spec.get("include_all_properties"):
            seeds |= sparql_ids("?s a wikibase:Property .", "all-properties", sel_cache)
        for pid in spec.get("property_selectors", ()):
            seeds |= sparql_ids(f"?s wdt:{pid} [] .", f"prop_{pid}", sel_cache)
        for qid in spec.get("class_selectors", ()):
            seeds |= sparql_ids(f"?s wdt:P31 wd:{qid} .", f"class_{qid}", sel_cache)
        for idx, raw_q in enumerate(spec.get("sparql_selectors", ()), 1):
            seeds |= sparql_ids(raw_q, f"custom_{args.cartridge or 'ids'}_{idx}", sel_cache)

        print(f"Total unique seed IDs: {len(seeds)}", flush=True)
        cached = load_cache(cache_path)
        cached = fetch_missing_entities(seeds, cached, cache_path, max(1, min(args.jobs, 6)))
        selected = {eid: cached[eid] for eid in seeds if eid in cached}

        for hop in range(closure_hops):
            needed = collect_closure_ids(selected, closure_props) - selected.keys()
            print(f"Closure hop {hop + 1}: {len(needed)} referenced P/Q entities", flush=True)
            if not needed:
                break
            cached = fetch_missing_entities(needed, cached, cache_path, max(1, min(args.jobs, 6)))
            for eid in needed:
                if eid in cached:
                    selected[eid] = cached[eid]
    else:
        selected = slice_from_dump(args.from_dump, seeds)
        for hop in range(closure_hops):
            needed = collect_closure_ids(selected, closure_props) - selected.keys()
            if not needed:
                break
            selected.update(slice_from_dump(args.from_dump, needed))

    manifest = project_cartridge(args.dest, selected, emit_formulas=emit_formulas, spec_meta=spec)
    print(json.dumps(manifest["counts"]), flush=True)


if __name__ == "__main__":
    main()
