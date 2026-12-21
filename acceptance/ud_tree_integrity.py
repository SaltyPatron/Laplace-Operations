"""Check a previously published recursive UD dependency tree against the original CoNLL-U HEAD arcs.

For aligned paths use corpus_intersection.py. Read-only. Select a source's deepest record by walking its actual paths, then
independently form the ordered tree from the raw word rows. No reingestion.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from workspace_integrity import Snapshot, array, deepest_path, verify_file_dag


def text_ids(db, labels):
    # Encoding as bytea hex keeps source data out of psql command syntax.
    labels = sorted(set(labels))
    values = ",".join("('" + x.encode().hex() + "')" for x in labels)
    return dict(db.rows(f"""SELECT json_build_array(label,laplace_id(label))
        FROM (SELECT convert_from(decode(raw,'hex'),'UTF8') label FROM (VALUES {values}) v(raw)) s"""))


def words(record):
    rows = {}
    for line in record.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 10:
            raise ValueError("expected ten CoNLL-U fields")
        if not fields[0].isdecimal():  # multiword ranges and decimal empty nodes have no basic HEAD
            continue
        key = int(fields[0])
        if key in rows or key <= 0 or not fields[6].isdecimal():
            raise ValueError("invalid word key or HEAD")
        rows[key] = fields[1], int(fields[6]), fields[7]
    return rows


def dependency_tree(db, rows, root):
    children = defaultdict(list)
    totals = Counter(x[0] for x in rows.values())
    seen = Counter()
    heads = {}
    labels = []
    for key, (form, parent, relation) in rows.items():
        if parent != 0 and parent not in rows:
            raise ValueError("unresolved HEAD")
        children[parent].append(key)
        seen[form] += 1
        parts = relation.split(":", 1)
        tail = [form] + ([str(seen[form])] if totals[form] > 1 else [])
        heads[key] = parts, tail
        labels.extend(parts + tail)
    if len(children[0]) != 1:
        raise ValueError("expected one basic dependency root")
    ids = text_ids(db, labels)
    if len(ids) != len(set(labels)):
        raise ValueError("missing word or relation handle")
    # Check every occurrence in source order. SQL composes only the small
    # expected head tuples. The input supplies every edge and its direction.
    expected = []
    for key, (parts, tail) in heads.items():
        rel = "laplace_compose(" + array([ids[p] for p in parts]) + ")"
        expected.append(f"({key},laplace_compose(ARRAY[{rel}] || {array([ids[x] for x in tail])}))")
    claims = dict(db.rows("SELECT json_build_array(k,h) FROM (VALUES " + ",".join(expected) + ") v(k,h)"))
    pending = [(children[0][0], root)]
    visited = set()
    depth = 0
    while pending:
        unique = sorted({node for key, node in pending if children[key]})
        paths = {}
        if unique:
            for node, parts in db.rows(f"""SELECT json_build_array(entity,laplace_parts(path))
                                          FROM laplace_physicalities({array(unique)})"""):
                if node in paths:
                    raise ValueError("ambiguous dependency node")
                paths[node] = parts
        following = []
        for key, node in pending:
            if key in visited:
                raise ValueError("cycle in source HEAD arcs")
            visited.add(key)
            ordered = sorted([key] + children[key])
            parts = paths.get(node, []) if children[key] else [node]
            if len(parts) != len(ordered) or parts[ordered.index(key)] != claims[key]:
                raise ValueError(f"stored head, position or children disagree at word {key}")
            following.extend((k, part) for k, part in zip(ordered, parts) if k != key)
        pending = following
        depth += 1
    if visited != set(rows):
        raise ValueError("disconnected dependency tree")
    return dict(words=len(rows), arcs=len(rows)-1, max_head_edges=depth-1,
                repeated_form_occurrences=sum(n for n in totals.values() if n > 1))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", type=Path)
    ap.add_argument("--trunk", required=True, help="registered Universal Dependencies witness ID")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    data = args.file.read_bytes()
    records = re.split(r"\r?\n(?:\r?\n)+", data.decode("utf-8-sig").strip())
    with Snapshot() as db:
        witnesses = db.rows("SELECT to_json(witness) FROM laplace_witnesses_named() WHERE name='Universal Dependencies treebanks'")
        if args.trunk not in witnesses:
            raise ValueError("unregistered Universal Dependencies witness")
        trunk = args.trunk
        walk = deepest_path(db, trunk)
        if not walk["verified"]:
            raise ValueError("invalid dependency source path")
        # CoNLL-U recipe stores [metadata, records] under each file. Locate
        # the actual filename tag through any grouped metadata nodes.
        branch = walk["branch"]
        file, record, tree = branch[2], branch[4], branch[5]
        filename = text_ids(db, [args.file.name])[args.file.name]
        names = db.rows(f"""WITH RECURSIVE m(id) AS (
            SELECT '{file["first"]}'::blake3 UNION
            SELECT (laplace_parts(p.path))[1] FROM m CROSS JOIN LATERAL laplace_physicalities(ARRAY[m.id]) p
            WHERE laplace_path_length(p.path)>1)
          SELECT to_json(t.entity) FROM m CROSS JOIN LATERAL laplace_physicalities(ARRAY[m.id]) p
          CROSS JOIN LATERAL laplace_physicalities(laplace_parts(p.path)) t
          WHERE laplace_parts(t.path)=ARRAY[laplace_id('filename'),'{filename}'::blake3]""")
        if not names or branch[3]["children"] != len(records) or branch[3]["ordinal"] != 2:
            raise ValueError("source file or record count differs")
        checked = dependency_tree(db, words(records[record["ordinal"]-1]), tree["id"])
        result = dict(source=trunk, source_tier=branch[0]["tier"], file=file["id"],
                      sha256=hashlib.sha256(data).hexdigest(), record_ordinal=record["ordinal"],
                      record=record["id"], tree=tree["id"], tree_tier=tree["tier"], **checked)
        result["dag"] = verify_file_dag(db, tree["id"])
    print(json.dumps(result))
    with args.out.open("x", encoding="utf-8") as out:
        json.dump(dict(**result, branch=branch), out, indent=2)
    return int(not result["dag"]["verified"])


if __name__ == "__main__":
    raise SystemExit(main())
