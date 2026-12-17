"""Evaluate every attested December formula and test witness isolation on the selected PostgreSQL server."""
import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

CLAIMS = """SET statement_timeout='240s';
WITH candidates AS MATERIALIZED (
 SELECT h.entity,a.tokens FROM laplace_above(ARRAY[laplace_text_id('formula')],1,2147483647) h
 JOIN attestation a ON a.claim=h.entity AND a.witness=:'source'::blake3 AND a.games>0
), parts AS MATERIALIZED (
 SELECT * FROM laplace_constituents(ARRAY(SELECT entity FROM candidates))
)
SELECT p.entity,c.tokens,p.child FROM parts p JOIN parts q ON q.entity=p.entity AND q.ordinal=2
 JOIN candidates c ON c.entity=p.entity WHERE q.child=laplace_text_id('formula') AND p.ordinal=3 ORDER BY p.entity;"""


def independently_check(row, original):
    """Check the current manuscript's closed forms without the native parser or a TeX runtime."""
    text = row["latex"]
    if text not in original or row["bindings"]:
        raise ValueError(f"Unverified source or dependent value for {text}")
    literal = re.fullmatch(r"\$([0-9]+(?:/[0-9]+)?)\$", text)
    fraction = re.fullmatch(r"\$\\(?:d|t)?frac\{([0-9]+)\}\{([0-9]+)\}\$", text)
    equality = re.fullmatch(r"\$([0-9]+)=([0-9]+)\+([0-9]+)\$", text)
    radical = re.fullmatch(r"\$(?:(\d+)\+(\d+)/)?\\sqrt([2-9])\$", text)
    if literal:
        expected = str(Fraction(literal[1]))
        operators = ["arith1#divide"] if "/" in text else []
    elif fraction:
        expected = str(Fraction(int(fraction[1]), int(fraction[2])))
        operators = ["arith1#divide"]
    elif radical:
        # Independently check the defining polynomial, the positive branch,
        # and the order of both OpenMath arguments, using exact fractions.
        steps = row["instructions"]
        root, = (i for i in steps if i.get("op") == "arith1#root")
        base, degree = (steps[arg] for arg in root["arguments"])
        n = int(radical[3])
        if any(not i.get("literal") or i["denominator"] != "1" or int(i["numerator"]) != value
               for i, value in ((base, n), (degree, 2))):
            raise ValueError(f"Incorrect OpenMath root arguments for {text}")
        shifted = radical[1] is not None
        shift = int(radical[1] or 0)
        squared = Fraction(int(radical[2])**2, n) if shifted else Fraction(n)
        for step, offset, square in ((root, 0, Fraction(n)), (steps[-1], shift, squared)):
            term = step["radical"]
            real = Fraction(int(step["numerator"]), int(step["denominator"]))
            coeff = Fraction(int(term["numerator"]), int(term["denominator"]))
            d = int(term["radicand"])
            if real != offset or d <= 1 or coeff <= 0 or coeff**2 * d != square:
                raise ValueError(f"Incorrect exact root for {text}")
        expected = (f"{shift}+" if shift else "") + (f"{coeff}*" if coeff != 1 else "") + f"sqrt({d})"
        operators = ["arith1#root"] + (["arith1#divide", "arith1#plus"] if shifted else [])
    elif equality:
        expected = str(int(equality[1]) == int(equality[2]) + int(equality[3])).lower()
        operators = ["arith1#plus", "relation1#eq"]
    else:
        raise ValueError(f"Need an independent check for {text} before publishing its result")
    if row["result"] != expected or [i["op"] for i in row["instructions"] if "op" in i] != operators:
        raise ValueError(f"Unexpected computation for {text}")


def comment_sources(path, edition, source, claims):
    """Use independently checked Lean placements, never a manuscript substring as a proxy."""
    data = json.loads(path.read_text(encoding="utf8"))
    if data["witness"] != source:
        raise ValueError("Comment readings belong to another edition")
    inventory = (edition / "verification/sources.tsv").read_text(encoding="utf8").splitlines()
    hashes = {p: digest for p, _, digest in (row.split("\t") for row in inventory[1:])
              if p.startswith("lean/") and p.endswith(".lean")}
    placements = Counter()
    evidence = {}
    for file in data["files"]:
        raw = Path(file["file"]).resolve()
        name = raw.relative_to(edition).as_posix()
        digest = hashes.pop(name)
        if not file["formulas"]:
            continue
        content = raw.read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"Changed comment source at {name}")
        for item in file["formulas"]:
            claim = item["claim"]
            if claims[claim][1] != item["expression"] or item["uses"] < 1:
                raise ValueError(f"Changed formula at {name}")
            placements[claim] += item["uses"]
            if placements[claim] > claims[claim][0]:
                raise ValueError(f"More placements than published for {claim}")
            evidence.setdefault(claim, []).append((content.decode("utf8"), item["uses"]))
    if hashes:
        raise ValueError("Incomplete Lean inventory")
    return placements, evidence


def statements(rows):
    # Materialize each closed, checked result once regardless of how many sections
    # use it. The source, operator dictionaries and calculation remain separate witnesses.
    triples = set()
    for r in rows:
        if r["status"] != "computed":
            continue
        if r["bindings"]:
            raise ValueError("Conditional results cannot be exported as unconditional statements")
        triples.add((r["latex"], "exact arithmetic result", r["result"]))
        for step in r["instructions"]:
            if "op" in step:
                triples.add((r["latex"], "uses OpenMath symbol", "http://www.openmath.org/cd/" + step["op"]))
    return triples


def write_statements(path, triples):
    with path.open("w", encoding="utf-8", newline="\n") as output:
        for triple in sorted(triples):
            if any(set(field) & set("\t\n\r\\") for field in triple):
                raise ValueError("Statement requires escaping")
            output.write("\t".join(triple) + "\t1\n")
    return len(triples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--database", default="laplace")
    parser.add_argument("--laplace", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--paper", type=Path, help="Original main.tex to check occurrences and exact integer ratios")
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--comments", type=Path, help="Verified formula placements from verify_comment_formulas.py")
    parser.add_argument("--statements", type=Path, help="Export independently checked, closed results for laplace witness")
    parser.add_argument("--verify-published", action="store_true", help="Check the separate calculation witness")
    args = parser.parse_args()
    if args.comments and not args.paper:
        parser.error("--comments requires --paper from the same edition")
    if args.statements and (not args.paper or args.statements.suffix != ".statement"):
        parser.error("--statements requires --paper and a .statement output path")

    def query(sql, **variables):
        cmd = ["psql", "-X", "-qAtw", "-h", args.host, "-d", args.database, "-v", "ON_ERROR_STOP=1"]
        for name, value in variables.items():
            cmd.extend(["-v", f"{name}={value}"])
        return subprocess.run(cmd, input=sql, encoding="utf-8", capture_output=True, check=True,
                              env=dict(os.environ, PGCLIENTENCODING="UTF8")).stdout.splitlines()

    authorities = [row.split("|") for row in query("""
        select name,witness from laplace_witnesses_named()
        where name in ('OpenAI Extended Riemann Hypothesis Formalization',
                       'OpenMath Content Dictionaries','Laplace LaTeX rational notation',
                       'Laplace exact arithmetic on December ERH');
    """)]

    def authority(name):
        found = [w for n, w in authorities if n == name]
        if len(found) != 1:
            raise ValueError(f"Expected one published witness for {name}: {found}")
        return found[0]

    source = authority("OpenAI Extended Riemann Hypothesis Formalization")
    dictionary = authority("OpenMath Content Dictionaries")
    notation = authority("Laplace LaTeX rational notation")
    claims = {}
    for row in query(CLAIMS, source=source):
        claim, tokens, expression = row.split("|")
        if claim in claims:
            raise ValueError(f"Duplicate claim {claim}")
        claims[claim] = (int(tokens), expression)
    program = [args.laplace]
    if args.config:
        program += ["--config", args.config]
    program += ["math", "-d", f"host={args.host} dbname={args.database}"]

    def run(ids, *bindings, src=source, cd=dictionary, mapping=notation):
        cmd = program + ["--source-id", src, "--dictionary-id", cd, "--notation-id", mapping,
                         "-" if len(ids) > 1 else ids[0], *bindings]
        child = subprocess.run(cmd, input="\n".join(ids) + "\n", capture_output=True, encoding="utf-8")
        if child.returncode not in (0, 3):
            raise RuntimeError(child.stderr)
        rows = [json.loads(line) for line in child.stdout.splitlines()]
        if [r["claim"] for r in rows] != list(ids):
            raise ValueError("Receipt count or order mismatch")
        for r in rows:
            if (r["source"], r["dictionary"], r["notation"], r["bindings"]) != (src, cd, mapping, list(bindings)):
                raise ValueError("Wrong authority or binding receipt")
            if r["status"] == "abstained":
                if r["result"] is not None or not r["reason"] or "instructions" in r:
                    raise ValueError("Unsupported input returned a result")
                missing = r.get("missingBindings", [])
                if (r["reason"] == "unbound variable") != bool(missing) or len(set(missing)) != len(missing):
                    raise ValueError(f"Incorrect binding obligations: {r}")
            elif r["status"] != "computed" or not r["instructions"]:
                raise ValueError(r)
        if (child.returncode == 3) != any(r["status"] == "abstained" for r in rows):
            raise ValueError("Incorrect disposition code")
        return rows

    rows = run(list(claims))
    if args.receipts:
        args.receipts.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                 encoding="utf-8", newline="\n")
    counts, dispositions = Counter(), Counter()
    examples = {}
    for row in rows:
        token_count, expected = claims[row["claim"]]
        if row.get("expression") != expected:
            raise ValueError(row)
        counts[row["status"]] += token_count
        dispositions[row.get("reason", row["status"])] += 1
        examples.setdefault(row["latex"], []).append(row)
    ratios = checked = comment_uses = 0
    if args.paper:
        original = args.paper.read_text(encoding="utf-8")
        uses, evidence = Counter(), {}
        if args.comments:
            edition = next(p for p in args.paper.resolve().parents if (p / "verification/sources.tsv").is_file())
            uses, evidence = comment_sources(args.comments, edition, source, claims)
        for row in rows:
            if row["status"] == "computed":
                key = row["claim"]
                if claims[key][0] > uses[key]:
                    independently_check(row, original)
                for text, count in evidence.get(key, []):
                    independently_check(row, text)
                    if text.count(row["latex"]) < count:
                        raise ValueError(f"Missing comment expression at {key}")
                    comment_uses += count
                checked += 1
        ratios_in_text = Counter(re.findall(r"\$[0-9]+/[0-9]+\$", original))
        if not ratios_in_text:
            raise ValueError("No simple ratios in the supplied source")
        for text, actual in ratios_in_text.items():
            instances = examples.get(text, [])
            if sum(claims[r["claim"]][0] - uses[r["claim"]] for r in instances) != actual:
                raise ValueError(f"Wrong number of occurrences for {text}")
            if any(r["result"] != str(Fraction(text[1:-1])) for r in instances):
                raise ValueError(f"Wrong rational value for {text}")
            ratios += actual
    for text, answer in (("$1/100$", "1/100"), ("$0=0+0$", "true"), ("$1/16$", "1/16")):
        if not examples.get(text) or any(r["result"] != answer for r in examples[text]):
            raise ValueError(f"Incorrect {text}: {examples.get(text)}")
    if len({r["subject"] for r in examples["$1/100$"]}) < 2:
        raise ValueError("Lost shared formula across sections")
    variable = examples["$1/(2q)$"][0]["claim"]
    for values, answer in (([], None), (["q=3"], "1/6"), (["q=-2"], "-1/4"),
                           (["q=0"], None), (["q=3", "r=2"], None)):
        if run([variable], *values)[0]["result"] != answer:
            raise ValueError(f"Wrong execution with {values}")
    indexed = examples["$x_i$"]
    if any(row.get("missingBindings") != ["x_i"] for row in indexed):
        raise ValueError("Indexed variable lost its subscript")
    assigned = run([r["claim"] for r in indexed], "x_i=-7/3")
    if any(r["result"] != "-7/3" or r["instructions"][0]["variable"] != "x_i" for r in assigned):
        raise ValueError("Explicit indexed binding changed")
    if run([indexed[0]["claim"]], "x=1")[0]["result"] is not None:
        raise ValueError("A base letter supplied an indexed binding")
    for text in (r"$\sqrt2$", r"$1+1/\sqrt2$"):
        if not examples.get(text) or any(r["status"] != "computed" for r in examples[text]):
            raise ValueError(f"Missing exact result for {text}")
        if run([examples[text][0]["claim"]], cd=notation)[0].get("reason") != "missing dictionary testimony":
            raise ValueError("A radical ran without OpenMath authority")
    sample = examples["$1/100$"][0]
    for changed, reason in ((dict(src=notation), "claim absent"), (dict(cd=notation), "missing dictionary"),
                            (dict(mapping=dictionary), "missing notation")):
        refusal = run([sample["claim"]], **changed)[0]
        if not refusal.get("reason", "").startswith(reason):
            raise ValueError(f"Authority isolation failed: {refusal}")
    # Independently inspect the instructions of every evaluated spelling using the stored ordered triples.
    evidence = {(i["symbol"], i["dictionaryClaim"], i["notationClaim"], i["op"], i["notation"])
                for r in rows + run([variable], "q=3") for i in r.get("instructions", []) if "op" in i}
    for symbol, definition, spelling, op, token in sorted(evidence):
        observed = query("""
            select a.claim, p.ordinal, laplace_text(p.child)
            from laplace_constituents(array[:'d'::blake3,:'s'::blake3]) p
            join attestation a on a.claim=p.entity and a.games>0
            where (a.claim=:'d' and a.witness=:'cd') or (a.claim=:'s' and a.witness=:'map')
            order by a.claim, p.ordinal;
        """, d=definition, s=spelling, cd=dictionary, map=notation)
        uri = "http://www.openmath.org/cd/" + op
        expected = sorted(f"{c}|{index}|{text}" for c, fields in (
            (definition, (uri, "OpenMath name", op.split("#")[1])),
            (spelling, (uri, "LaTeX notation", token))) for index, text in enumerate(fields, 1))
        if observed != expected or query("select laplace_text_id(:'u');", u=uri) != [symbol]:
            raise ValueError(f"Incorrect operation trace: {observed}")
    triples = statements(rows)
    exported = write_statements(args.statements, triples) if args.statements else 0
    calculation = intersection = None
    if args.verify_published:
        calculation = authority("Laplace exact arithmetic on December ERH")
        stored = query("""
            with outcomes as materialized (
                select claim, games, tokens, score from attestation
                where witness=:'calc'::blake3 and claim<>witness
            ), parts as materialized (
                select * from laplace_constituents(array(select claim from outcomes))
            )
            select a.claim, s.child, laplace_text(s.child), laplace_text(p.child), o.child, laplace_text(o.child),
                   a.games, a.tokens, a.score, exists (
                       select from attestation where witness=:'source'::blake3 and claim=a.claim
                   )
            from outcomes a join parts s on s.entity=a.claim and s.ordinal=1
                 join parts p on p.entity=a.claim and p.ordinal=2
                 join parts o on o.entity=a.claim and o.ordinal=3;
        """, calc=calculation, source=source)
        ids = {"http://www.openmath.org/cd/" + op: symbol for symbol, _, _, op, _ in evidence}
        operator = sample["instructions"][-1]
        intersection = dict(expression=sample["expression"], operator=operator["symbol"],
                            sourceClaims=sorted(r["claim"] for r in examples[sample["latex"]]),
                            dictionaryClaim=operator["dictionaryClaim"], notationClaim=operator["notationClaim"])
        actual = set()
        for record in stored:
            claim, sid, subject, predicate, oid, obj, games, tokens, score, author = record.split("|")
            if (games, tokens, score, author) != ("1", "1", "1", "f"):
                raise ValueError(f"Repeated, misattributed or unsupported result: {record}")
            if any(r["expression"] != sid for r in examples[subject]):
                raise ValueError("Computed subject did not reuse manuscript identity")
            if predicate == "uses OpenMath symbol" and ids[obj] != oid:
                raise ValueError("Computed operation did not reuse dictionary identity")
            if sid == sample["expression"]:
                intersection["operationClaim" if predicate == "uses OpenMath symbol" else "resultClaim"] = claim
            actual.add((subject, predicate, obj))
        if actual != triples or len(stored) != len(triples):
            raise ValueError(f"Computed testimony mismatch: {actual ^ triples}")
    print(json.dumps(dict(source=source, dictionary=dictionary, notation=notation, claims=len(rows),
                          checked=checked, comment_uses_checked=comment_uses, exported=exported,
                          calculation=calculation, intersection=intersection,
                          occurrences=counts, expressions=len({v[1] for v in claims.values()}),
                          operations_checked=len(evidence), source_ratios_checked=ratios,
                          dispositions=dispositions), indent=2))


if __name__ == "__main__":
    main()
