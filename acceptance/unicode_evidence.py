"""Read-only comparison of publisher IDS trees with admitted Unicode descriptions."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import socket
import sys

from corpus_plan import OPS, installed
from workspace_integrity import Snapshot


def properties(path):
    # Unicode Core Specification §18.2.1. Read the release's property ranges.
    arities = {"IDS_Unary_Operator": 1, "IDS_Binary_Operator": 2, "IDS_Trinary_Operator": 3}
    operators = {}
    leaves = {0xFF1F, *range(0x31C0, 0x31E6)}
    for line in path.read_text(encoding="utf-8").splitlines():
        data = line.partition("#")[0].strip()
        if not data:
            continue
        span, name = map(str.strip, data.split(";"))
        if name not in arities and name not in ("Ideographic", "Radical"):
            continue
        bounds = span.split("..")
        for cp in range(int(bounds[0], 16), int(bounds[-1], 16) + 1):
            if name in arities:
                operators[chr(cp)] = arities[name]
            else:
                leaves.add(cp)
    if set(operators.values()) != {1, 2, 3}:
        raise ValueError("Missing IDS operator properties")
    return operators, leaves


def description(text, operators, leaves):
    """Return the exact prefix tree. Keep extensions and incomplete descriptions separate."""
    stack = []
    for char in reversed(text):
        if char in operators:
            n = operators[char]
            if len(stack) < n:
                return None
            stack.append([char, *(stack.pop() for _ in range(n))])
        else:
            cp = ord(char)
            if cp not in leaves and not (0xE000 <= cp <= 0xF8FF or 0xF0000 <= cp <= 0xFFFFD
                                        or 0x100000 <= cp <= 0x10FFFD):
                return None
            stack.append(char)
    return stack[0] if len(stack) == 1 else None


def descriptions(db, witness=None):
    # Retain the U-source identifier. Field 2 may denote a related variant
    # and is not an unconditional assertion of character identity.
    if witness is not None and (len(witness)!=32 or set(witness)-set('0123456789abcdef')):
        raise ValueError("Invalid Unicode witness ID")
    selected = " AND w.witness='" + witness + "'::blake3" if witness else ""
    return db.rows("""
    WITH claims AS MATERIALIZED (
        SELECT p.entity, laplace_parts(p.path) k, w.witness, w.lineage
        FROM laplace_containers(ARRAY[laplace_id('ideographic description')],'{}'::smallint[]) p
        JOIN public.attestation a ON a.claim=p.entity AND a.games>0
        JOIN laplace_witnesses_named() w USING(witness)
        WHERE w.name='Unicode Character Database' """ + selected + """ AND laplace_path_length(p.path)=3
          AND (laplace_parts(p.path))[2]=laplace_id('ideographic description'))
    SELECT json_build_array(laplace_text(k[1]), laplace_text(k[3]), k[3], entity, witness, lineage)
    FROM claims ORDER BY witness, entity""")


def stored_trees(db, roots):
    from workspace_integrity import array
    paths = {}
    todo = set(roots)
    while todo:
        rows = db.rows(f"""SELECT json_build_array(p.entity,laplace_codepoint(p.entity),laplace_parts(p.path),
                   p.entity=laplace_compose(laplace_parts(p.path)))
            FROM laplace_physicalities({array(sorted(todo))}) p""")
        for key, _, children, verified in rows:
            if not verified or paths.setdefault(key, children) != children:
                raise ValueError(f"Conflicting physicality or content hash for {key}")
        singles = todo - paths.keys()
        if singles:
            for key, cp in db.rows(f"""SELECT json_build_array(id,laplace_codepoint(id))
                    FROM unnest({array(sorted(singles))}) id"""):
                if cp is None:
                    raise ValueError(f"Unresolved description child {key}")
                paths[key] = chr(cp)
        todo = {child for key in todo if isinstance(paths[key], list) for child in paths[key]} - paths.keys()

    def expand(key):
        value = paths[key]
        return value if isinstance(value, str) else [expand(child) for child in value]
    return {root: expand(root) for root in roots}


def compare(ucd, db, witness=None):
    operators, leaves = properties(ucd / "PropList.txt")
    source = (ucd / "USourceData.txt").read_bytes()
    lines = source.decode("utf-8-sig").splitlines()
    entries = {}
    for line in lines:
        if not line or line.startswith("#"):
            continue
        fields = line.split(";")
        if fields[5]:
            if fields[0] in entries:
                raise ValueError("Duplicate U-source identifier")
            entries[fields[0]] = fields
    claims = descriptions(db, witness)
    trees = stored_trees(db, {row[2] for row in claims})
    counts = Counter()
    differences = {}
    expected = {(key, row[5]) for key, row in entries.items()}
    observed = {(key, text) for key, text, *_ in claims}
    for key, text, root, claim, witness, lineage in claims:
        if (key, text) not in expected:
            continue
        parsed = description(text, operators, leaves)
        if parsed is None:
            counts["outside_grammar"] += 1
            continue
        if isinstance(parsed, str):
            kind = "single"
        else:
            kind = "nested" if any(isinstance(v, list) for v in parsed) else "simple"
        actual = trees[root]
        counts[kind] += 1
        if parsed != actual:
            counts[kind + "_different"] += 1
            differences[key] = dict(text=text, expected=parsed, stored=actual, claim=claim,
                                    status=entries[key][1], reference=entries[key][2], witness=witness)
    return dict(source=lines[0], sha256=hashlib.sha256(source).hexdigest(), publisher=len(expected),
                admitted=len(claims), witnesses=sorted({(w, l) for _, _, _, _, w, l in claims}),
                missing=sorted(expected - observed), extra=sorted(observed - expected),
                counts=counts, differences=differences)


def check_desktop(ucd, witness=None):
    from installed_parity import desktop
    from role_evidence import turn_context
    config = desktop()
    query = turn_context(config)[-1]

    class Read:
        @staticmethod
        def rows(sql):
            return query("SELECT coalesce(json_agg(row_to_json(t)->'json_build_array'),'[]'::json) "
                         "FROM (" + sql + ") t")

    report = compare(ucd, Read(), witness)
    report.update(host=config['host'], database=config['db'], checked_witness=witness)
    return report


def main():
    if socket.gethostname().split(".")[0].lower() != "hart-server":
        raise ValueError("Expected staging")
    revision, _, _, env = installed()
    os.environ["LAPLACE_CONNINFO"] = "host=/tmp dbname=laplace user=laplace"
    with Snapshot() as db:
        report = compare(Path(env["LAPLACE_DATA"]) / "UCD/Public/UCD/latest/ucd", db)
        report["database"] = db.rows("""SELECT json_build_array(current_database(),current_setting('server_version_num'),
                                        laplace_highway_fingerprint())""")[0]
    report["release"] = revision
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["missing"] or report["extra"] or report["differences"] or not report["publisher"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--desktop"]:
        import argparse
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--desktop', required=True, type=Path, metavar='UCD')
        parser.add_argument('--witness')
        args = parser.parse_args()
        result = check_desktop(args.desktop, args.witness)
        print(json.dumps(result, sort_keys=True))
        sys.exit(int(bool(result['missing'] or result['extra'] or result['differences'] or not result['publisher'])))
    if sys.argv[1:] == ["--worker"]:
        sys.exit(main())
    if sys.argv[1:]:
        sys.exit("Usage: python acceptance/unicode_evidence.py")
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    from installed_parity import linux_files
    script = "acceptance/unicode_evidence.py"
    files = [script, "acceptance/corpus_plan.py", "acceptance/workspace_integrity.py", *linux_files("hart-server")]
    sys.exit(execute("hart-server", package("Laplace-Operations", OPS, files),
                     ["python3", "-B", script, "--worker"], capture=False).returncode)
