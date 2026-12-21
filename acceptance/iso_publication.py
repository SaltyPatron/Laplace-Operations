"""Compare ISO publisher records to the installed witness, paths and standings."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re
from xml.etree import ElementTree

from installed_parity import desktop
from role_evidence import turn_context
from ud_publication import sql_json


def publisher_rows(root):
    for file, fields in (
        ("iso-639-3.tab", {"Ref_Name": "name", "Part2b": "iso 639-2b", "Part2t": "iso 639-2t",
                           "Part1": "iso 639-1", "Comment": "note"}),
        ("iso-639-3_Retirements.tab", {"Effective": "retirement effective date", "Change_To": "replaced by",
                                       "Ret_Remedy": "retirement remedy", "Ref_Name": "name"}),
    ):
        with (root / file).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                for field, label in fields.items():
                    if row[field]:
                        yield row["Id"], None, label, row[field]
    registry = (root / "iana/language-subtag-registry.txt").read_text(encoding="utf-8-sig")
    for entry in registry.split("\n%%\n")[1:]:
        fields = dict(line.split(": ", 1) for line in entry.splitlines() if ": " in line and not line.startswith(" "))
        subject = fields.get("Tag") or fields["Subtag"]
        for field, label in (("Added", "registry addition date"), ("Deprecated", "registry deprecation date")):
            if field in fields:
                yield subject, None, label, fields[field]
    for path in (root / "cldr/bcp47").glob("*.xml"):
        for key in ElementTree.parse(path).iter("key"):
            if "since" in key.attrib:
                yield key.attrib["name"], None, "since CLDR version", key.attrib["since"]
            for item in key.findall("type"):
                if "since" in item.attrib:
                    yield key.attrib["name"], item.attrib["name"], "since CLDR version", item.attrib["since"]
    for loc in ElementTree.parse(root / "cldr/likelySubtags.xml").iter("likelySubtag"):
        if "origin" in loc.attrib:
            yield loc.attrib["from"], None, "likely subtag origin", loc.attrib["origin"]
    supplemental = ElementTree.parse(root / "cldr/supplementalData.xml")
    for cal in supplemental.iter("calendar"):
        for era in cal.iter("era"):
            if "end" in era.attrib:
                yield cal.attrib["type"], era.attrib["type"], "end date", era.attrib["end"]
    for ref in supplemental.iter("reference"):
        if "uri" in ref.attrib:
            yield ref.attrib["type"], None, "reference URI", ref.attrib["uri"]


def verify(root, witness, query):
    if not re.fullmatch("[0-9a-f]{32}", witness):
        raise ValueError("Expected an ISO witness ID")
    rows = Counter(publisher_rows(root))
    if not rows:
        raise ValueError("No ISO publisher rows")
    values = [(*row, n) for row, n in rows.items()]
    # The same tuple can be supplied by multiple ISO files. Require at least
    # the original occurrences from the checked fields of this edition.
    return query(f"""
        WITH raw AS MATERIALIZED (
            SELECT v->>0 AS subject, v->>1 AS member, v->>2 AS predicate,
                   v->>3 AS object, (v->>4)::int AS occurrences
            FROM jsonb_array_elements({sql_json(values)}) v),
        expected AS MATERIALIZED (
            SELECT raw.*, laplace_compose(ARRAY[
                CASE WHEN member IS NULL THEN laplace_text_id(subject)
                     ELSE laplace_compose(ARRAY[laplace_text_id(subject),laplace_text_id(member)]) END,
                laplace_text_id(predicate),laplace_text_id(object)]) AS id
            FROM raw),
        found AS (
            SELECT e.*, a.tokens, c.matches FROM expected e
            LEFT JOIN attestation a ON a.claim=e.id AND a.witness='{witness}'::blake3
            LEFT JOIN consensus c ON c.claim=e.id),
        counted AS (
            SELECT predicate, sum(occurrences) AS raw_rows, count(*) AS claims,
                   count(*) FILTER (WHERE coalesce(tokens,0)<occurrences OR coalesce(matches,0)=0) AS missing
            FROM found GROUP BY predicate),
        issues AS (SELECT subject,member,predicate,object,occurrences,tokens,matches FROM found
                   WHERE coalesce(tokens,0)<occurrences OR coalesce(matches,0)=0 ORDER BY predicate,subject LIMIT 10)
        SELECT json_build_object('fields',(SELECT json_agg(c ORDER BY c.predicate) FROM counted c),
            'examples',(SELECT json_agg(i) FROM issues i), 'missing',(SELECT sum(missing) FROM counted))""")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("witness")
    args = parser.parse_args()
    config = desktop()
    report = verify(args.root, args.witness, turn_context(config)[-1])
    print(json.dumps(dict(witness=args.witness, database=config["db"], host=config["host"],
                          revisions=config["revisions"], **report), ensure_ascii=False))
    raise SystemExit(int(report["missing"] != 0))
