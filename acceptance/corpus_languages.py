"""Inventory actual tagged data. Only counts and public language identifiers leave the source host."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
import gzip
import json
from pathlib import Path
import socket
import sys
import zipfile
from xml.etree import ElementTree as ET

from installed_parity import OPS, linux, linux_files


def wiktionary(lines):
    counts = Counter()
    targets = Counter()
    for line in lines:
        entry = json.loads(line)
        if entry.get("word"):
            counts[entry.get("lang_code") or ""] += 1
        for row in entry.get("translations", ()):
            if row.get("word"):
                targets[row.get("lang_code") or row.get("code") or ""] += 1
        for sense in entry.get("senses", ()):
            for row in sense.get("translations", ()):
                if row.get("word"):
                    targets[row.get("lang_code") or row.get("code") or ""] += 1
    return counts, targets


def dictionary(path, workers):
    counts, targets = Counter(), Counter()
    def merge(result):
        entries, translations = result.result()
        counts.update(entries)
        targets.update(translations)
    opener = gzip.open if path.suffix == ".gz" else open
    with ProcessPoolExecutor(workers) as pool, opener(path, "rb") as stream:
        queue = []
        while lines := stream.readlines(2**21):
            queue.append(pool.submit(wiktionary, lines))
            if len(queue) >= 2 * workers:
                merge(queue.pop(0))
        for pending in queue:
            merge(pending)
    return counts, targets


def collect(data, group, workers):
    stats = defaultdict(Counter)
    if group == "dictionaries":
        for name, pattern in [("Wiktionary", "raw-wiktextract-data*.jsonl*"),
                              ("Kaikki", "kaikki.org-dictionary-English*.jsonl")]:
            path, = (data / "Wiktionary").glob(pattern)
            stats[name], stats[name + "-translations"] = dictionary(path, workers)
            print(name, sum(stats[name].values()), len(stats[name]), file=sys.stderr, flush=True)
    elif group == "ud-release":
        stats["UD"].update(json.loads(Path("treebanks.json").read_text()))
    elif group == "parallel":
        for xml in (data / "OMW-2.0").glob("omw-*/omw-*/*.xml"):
            with xml.open("rb") as stream:
                for _, element in ET.iterparse(stream, events=("start",)):
                    if element.tag.endswith("Lexicon"):
                        stats["OMW"][element.attrib["language"]] += 1
                        break
                else:
                    raise ValueError(str(xml))
        for path in (data / "OpenSubtitles").glob("*.txt.zip"):
            pair = path.name.split(".")[0]
            with zipfile.ZipFile(path) as archive:
                for code in pair.split("-"):
                    if not archive.getinfo(f"OpenSubtitles.{pair}.{code}").file_size:
                        raise ValueError(f"Missing alignment side {pair}/{code}")
                    stats["OPUS-archives"][code] += 1
        for path in (data / "OpenSubtitles/extracted").rglob("OpenSubtitles.*-*.*"):
            if path.name.rsplit(".", 1)[-1] in path.name.split(".")[1].split("-"):
                stats["OPUS-files"][path.name.rsplit(".", 1)[-1]] += 1
        ud, = [p for p in (data / "UD-Treebanks").glob("ud-treebanks-*") if p.is_dir()]
        for path in ud.rglob("*.conllu"):
            stats["UD"][path.name.split("_", 1)[0]] += 1
        with (data / "Tatoeba/sentences_detailed.csv").open("rb") as stream:
            for row in stream:
                stats["Tatoeba"][row.split(b"\t", 2)[1].decode()] += 1
    elif group == "knowledge":
        with (data / "ConceptNet/assertions.csv").open("rb") as stream:
            for row in stream:
                for term in row.split(b"\t", 4)[2:4]:
                    if term.startswith(b"/c/"):
                        stats["ConceptNet"][term.split(b"/", 3)[2].decode()] += 1
        with (data / "GeoNames/extracted/alternateNamesV2.txt").open("rb") as stream:
            for row in stream:
                label = row.split(b"\t", 3)[2].decode()
                if label not in ("post", "link", "iata", "icao", "faac", "abbr", "wkdt", "unlc", "phon", "fr_1793"):
                    stats["GeoNames"][label] += 1
    if not stats or not all(stats.values()):
        raise ValueError("No tagged records")
    return stats


def mapping(data, manifest):
    with (data / "ISO639/iso-639-3.tab").open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    codes = {row[k]: row["Id"] for row in rows for k in ("Id","Part1","Part2b","Part2t") if row[k]}
    aliases = {}
    with (manifest / "slots/language.tsv").open() as stream:
        slots = {row["slot"]: row["key"] for row in csv.DictReader(
                 (s for s in stream if not s.startswith("#")), delimiter="\t") if row["status"]=="live"}
    aliases.update({code: code for code in slots.values()})
    with gzip.open(manifest / "slots/keys.tsv.gz", "rt") as stream:
        for line in stream:
            if line.startswith("language\t"):
                _, key, slot = line.rstrip("\n").split("\t")
                aliases[key] = slots[slot]
    return codes, aliases, {r["Id"]: [r["Scope"], r["Language_Type"], r["Ref_Name"]] for r in rows}


def classify(stats, codes, aliases, labels):
    output = {}
    for group, counts in stats.items():
        resolved, unknown, unbound = Counter(), Counter(), Counter()
        for tag, count in counts.items():
            base = tag.replace("_","-").split("-", 1)[0].lower()
            code = codes.get(base)
            if not code or labels[code][0] not in ("M","I"):
                unknown[tag] += count
                continue
            resolved[code] += count
            if aliases.get(tag) != code:
                unbound[tag] += count
        output[group] = dict(records=sum(counts.values()), tags=counts, codes=resolved, unknown=unknown,
                             unmapped_exact=unbound, iso={key: labels[key] for key in resolved})
    return output


def summarize(results):
    sources = {}
    for path in results:
        groups = json.loads(path.read_text(encoding="utf-8-sig"))
        if list(groups)==["UD"] and "UD" in sources:
            sources.pop("UD")
        if sources.keys() & groups.keys():
            raise ValueError("Multiple results for one source")
        sources.update(groups)
    labels = {}
    for entry in sources.values():
        for code, classification in entry["iso"].items():
            if labels.setdefault(code, classification) != classification:
                raise ValueError("ISO tables disagree for " + code)
    codes = {name:set(entry["codes"]) for name, entry in sources.items()}
    def group(*names):
        return set().union(*(codes.get(name, set()) for name in names))
    parallel = group("OMW","UD","Tatoeba","OPUS-files","OPUS-archives")
    headwords = group("Wiktionary","Kaikki")
    translations = group("Wiktionary-translations","Kaikki-translations")
    lexical = parallel | headwords | translations
    return dict(
        scope="source metadata and content, excluding unresolved and collective identifiers",
        identifiers=len(labels),
        classifications=Counter(f"{row[0]}/{row[1]}" for row in labels.values()),
        source_identifiers={key:len(value) for key,value in codes.items()},
        unresolved_tags={key:len(entry["unknown"]) for key,entry in sources.items()},
        overlapping={k:{n:len(s & t) for n,t in codes.items()} for k,s in codes.items()},
        grammar_and_parallel=len(parallel), with_headwords=len(parallel | headwords),
        with_dictionary_translations=len(lexical),
        with_conceptnet=len(lexical | group("ConceptNet")),
        place_names_only=len(group("GeoNames") - lexical - group("ConceptNet")),
        dictionary_and_ud_and_tatoeba=len(headwords & group("UD") & group("Tatoeba")),
        translation_target_only=len(translations - group("ConceptNet","GeoNames") - parallel - headwords))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=("parallel", "knowledge", "dictionaries", "summary", "ud-release"))
    parser.add_argument("reports", type=Path, nargs="*")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if args.group == "summary" and args.reports:
        print(json.dumps(summarize(args.reports), indent=2))
        return
    if args.group == "summary" or (args.reports and args.group!="ud-release") or args.workers < 1:
        parser.error("Supply report paths for summary only, and positive worker counts")
    if args.worker:
        if socket.gethostname().split(".")[0] != "hart-server":
            raise ValueError("Unexpected source host")
        config = linux("hart-server")
        root = Path(config["data"])
        stats = collect(root, args.group, args.workers)
        print(json.dumps(classify(stats, *mapping(root, config["share"] / "manifest")),
                         ensure_ascii=True, sort_keys=True))
        return
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    name = "acceptance/corpus_languages.py"
    files = list(package("Laplace-Operations", OPS, [name, *linux_files("hart-server")]))
    if args.group=="ud-release":
        if len(args.reports)!=1:
            parser.error("Supply one GCS UD release manifest for language metadata")
        manifest = json.loads(args.reports[0].read_text())
        counts = Counter(Path(p).name.split("_",1)[0] for p in manifest["files"] if p.endswith(".conllu"))
        if not counts:
            raise ValueError("No treebank entries")
        files.append(("Laplace-Operations/treebanks.json",json.dumps(counts).encode()))
    sys.exit(execute("hart-server", files,
        ["ionice","-c","3","nice","-n","19","python3","-B",name,args.group,"--worker","--workers",str(args.workers)],
        capture=False, timeout=None).returncode)


if __name__ == "__main__":
    main()
