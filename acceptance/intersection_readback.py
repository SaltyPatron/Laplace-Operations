"""Check public UD / OPUS fixture claims in a populated installation without publishing the examples."""
import argparse
import json
from pathlib import Path
import re
import sys

from installed_parity import OPS, desktop, linux, linux_files
from role_evidence import turn_context
from workspace_integrity import array


def handles(receipt):
    pub = receipt["publication"]
    claims = [row[0] for row in pub["testimonies"]]
    positive = pub["translation_claim"]
    negative = pub["negative"]
    if not (len(claims) == len(set(claims)) == 5 and positive in claims and negative not in claims):
        raise ValueError("Expected the four UD layer claims, the aligned translation and a control")
    return dict(translation=positive, control=negative, sentence=pub["sentence"],
                grammar=sorted(set(claims) - {positive}))


def check(config, ids):
    _, _, _, _, query = turn_context(config)
    positive, control, sentence = (ids[key] for key in ("translation", "control", "sentence"))
    claims = [positive, control, *ids["grammar"]]
    if len(set(claims)) != 6 or not re.fullmatch("[a-f0-9]{32}", sentence):
        raise ValueError("Invalid comparison handles")
    selected = array(claims)
    result = query(f"""
    WITH sources AS MATERIALIZED (
      SELECT name,witness,lineage FROM laplace_witnesses_named()
      WHERE name IN ('OpenSubtitles','Universal Dependencies treebanks')
    ), observed AS (
      SELECT t.claim,s.name,t.source,s.lineage,t.context,t.occurrences
      FROM laplace_testimony({selected}, ARRAY(SELECT witness FROM sources ORDER BY witness)) t
      JOIN sources s ON s.witness=t.source
    ), edge AS (
      SELECT laplace_parts(path) AS parts FROM laplace_physicalities({array([positive])})
    )
    SELECT json_build_object(
      'database',current_database(),'pg',current_setting('server_version_num'),
      'sources',COALESCE((SELECT json_agg(s ORDER BY name,witness) FROM sources s),'[]'),
      'testimony',COALESCE((SELECT json_agg(t ORDER BY claim,source,context) FROM observed t),'[]'),
      'endpoints',(SELECT count(DISTINCT anchor)
        FROM edge CROSS JOIN LATERAL unnest(ARRAY[parts[1],parts[3]]) AS sides(anchor)
        WHERE cardinality(parts)=3 AND parts[2]=laplace_id('translation') AND parts[3]='{sentence}'::blake3
          AND EXISTS (SELECT FROM laplace_containers(ARRAY[anchor],'{{}}'::smallint[]) p
                      WHERE p.entity='{positive}'::blake3)))
    """)
    expected = {positive: "OpenSubtitles", **{claim: "Universal Dependencies treebanks" for claim in ids["grammar"]}}
    observed = {row["claim"] for row in result["testimony"] if row["occurrences"] > 0
                and expected.get(row["claim"]) == row["name"]}
    wrong = [row for row in result["testimony"] if expected.get(row["claim"]) != row["name"]]
    result.update(host=config["host"], engine=config["revisions"]["Laplace-Engine"], inputs=ids,
                  supported=sorted(observed), missing=sorted(expected.keys() - observed),
                  unexpected=wrong, passed=len(observed) == 5 and not wrong and result["endpoints"] == 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="JSON from corpus_intersection.py --fixture")
    parser.add_argument("--host", choices=["hart-server"])
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    data = json.loads(args.receipt.read_text(encoding="utf-8-sig"))
    ids = data if args.worker else handles(data)
    if args.host and not args.worker:
        array([ids["translation"], ids["control"], ids["sentence"], *ids["grammar"]])
        sys.path.insert(0, str(OPS / "installation"))
        from linux_job import execute, package
        script = "acceptance/intersection_readback.py"
        files = [script, "acceptance/role_evidence.py", "acceptance/workspace_integrity.py", *linux_files(args.host)]
        inputs = list(package("Laplace-Operations", OPS, files))
        inputs.append(("Laplace-Operations/handles.json", json.dumps(ids).encode()))
        return execute(args.host, inputs, ["python3", "-B", script, "--worker", "--host",
                                           args.host, "handles.json"], capture=False).returncode
    result = check(linux(args.host) if args.host else desktop(), ids)
    print(json.dumps(result, sort_keys=True))
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
