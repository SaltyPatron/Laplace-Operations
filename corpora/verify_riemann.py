"""Read a published source from the live substrate and compare it to local inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from riemann_roots import manifest
from riemann_displays import verify_displays


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("openai-erh-2026", "alpoge-rh-2026"))
    parser.add_argument("--root", type=Path, default=os.environ.get("LAPLACE_DATA"))
    parser.add_argument("--host", default=os.environ.get("PGHOST"))
    parser.add_argument("--database", default="laplace")
    parser.add_argument("--source-id", help="Select an exact published edition when several share a name")
    parser.add_argument("--roots", type=Path, help="recomputed file roots from riemann_roots.py")
    parser.add_argument("--legacy-without-pdf", action="store_true", help="Use the earlier source inventory that omitted PDF inputs")
    args = parser.parse_args()
    if not args.root or not args.host:
        parser.error("specify --root and --host or set LAPLACE_DATA and PGHOST")

    def read(sql, **bindings):
        cmd = ["psql", "-X", "-qAtw", "-v", "ON_ERROR_STOP=1", "-h", args.host, "-d", args.database]
        for key, value in bindings.items():
            cmd.extend(["-v", f"{key}={value}"])
        response = subprocess.run(cmd, input=sql + ";\n", capture_output=True, encoding="utf-8",
                                  env=dict(os.environ, PGCLIENTENCODING="UTF8"))
        if response.returncode:
            raise RuntimeError(response.stderr)
        return response.stdout.splitlines()

    def one(sql, **bindings):
        rows = read(sql, **bindings)
        if len(rows) != 1:
            raise RuntimeError(f"Expected a unique row, got {len(rows)} from {sql}")
        return rows[0]

    december = args.source == "openai-erh-2026"
    root, hashes = manifest(args.root, args.source, include_pdf=not args.legacy_without_pdf)
    files = list(hashes)
    if december:
        name = "OpenAI Extended Riemann Hypothesis Formalization"
        focus, = root.glob("preprints/*/build/main.tex")
    else:
        name = "Alpoge Riemann Hypothesis Formalization"
        focus = root / "lean/src/Main.lean"
    ordinal = files.index(focus.relative_to(root).as_posix()) + 1
    if args.source_id:
        witness = one("select witness from laplace_witnesses_named() where name=:'name' and witness=:'id'::blake3",
                      name=name, id=args.source_id)
    else:
        witness = one("select witness from laplace_witnesses_named() where name=:'name'", name=name)
    rows = read("""
        select c.ordinal, c.child, c.run_length
        from laplace_constituents(array[:'parent'::blake3]) c order by c.ordinal
    """, parent=witness)
    if len(rows) != 2:
        raise ValueError("Source must comprise its record and files")
    collection = rows[1].split("|")[1]
    total, file_id = one("""
        select sum(run_length), min(child::text) filter (where ordinal=:ord)
        from laplace_constituents(array[:'collection'::blake3])
    """, collection=collection, ord=ordinal).split("|")
    if int(total) != len(files) or not file_id:
        raise ValueError(f"Incomplete file collection {total}/{len(files)}")

    def child(parent, index):
        return one("select child from laplace_constituents(array[:'p'::blake3]) where ordinal=:idx",
                   p=parent, idx=index)

    metadata = child(file_id, 1)
    packaging = child(metadata, 2)
    label = one("select laplace_text(:'id'::blake3)", id=child(packaging, 1))
    if label != "packaging":
        raise ValueError(f"Expected original syntax, got {label}")
    syntax = child(packaging, 2)
    digest = one("select encode(sha256(convert_to(laplace_text(:'id'::blake3),'UTF8')),'hex')", id=syntax)
    raw = focus.read_bytes()
    if digest != hashlib.sha256(raw).hexdigest():
        raise ValueError(f"The syntax tree did not reproduce {focus.name}")
    report = dict(host=args.host, database=args.database, source=args.source, witness=witness,
                  collection=collection, files=int(total), file=focus.name, file_id=file_id, ordinal=ordinal,
                  syntax=syntax, bytes=len(raw), sha256=digest)
    if args.roots:
        expected = json.loads(args.roots.read_text(encoding="utf-8"))
        if expected["source"] != args.source or len(expected["files"]) != len(files):
            raise ValueError("Recomputed file set belongs to a different source or is incomplete")
        # Keep the two indexed frontier reads in one snapshot. The cardinality
        # estimate for a single collection says nothing about its width. An
        # ordinal-by-file nested loop here compares every file to every other.
        placements = read("""
            with files as materialized (
                select ordinal, child, run_length from laplace_constituents(array[:'collection'::blake3])
            )
            select ordinal, child, run_length::text from files
            union all
            select 0, entity, child::text
            from laplace_constituents(array(select distinct child from files))
            where ordinal=2
        """, collection=collection)
        bodies, locations = {}, []
        for placement in placements:
            at, key, value = placement.split("|")
            if at == "0":
                if key in bodies:
                    raise ValueError(f"Ambiguous content for file {key}")
                bodies[key] = value
            else:
                locations.append((int(at), key, int(value)))
        actual = []
        for n, (at, key, run) in enumerate(sorted(locations), start=1):
            if at != n or run < 1 or len(actual) + run > len(files):
                raise ValueError(f"Invalid file placement {at}, run {run}")
            for _ in range(run):
                actual.append(f"{len(actual) + 1}|{bodies[key]}")
        for i, (path, entry, row) in enumerate(zip(files, expected["files"], actual, strict=True), start=1):
            if entry[:2] != [path, hashes[path]] or row != f"{i}|{entry[2]}":
                raise ValueError(f"Content mismatch at file {i} ({path}): {row} vs {entry}")
        report["roots_matched"] = len(actual)
        summary = one("""
            select count(*), sum(games), sum(tokens) from attestation
            where witness=:'root'::blake3 and claim<>witness
        """, root=witness)
        distinct, games, tokens = map(int, summary.split("|"))
        if games != expected["observations"] or tokens != sum(expected["relations"].values()):
            raise ValueError(f"Testimony differs from recomposition: {games} observations, {tokens} statements")
        report.update(claim_rows=distinct, observations=games, statements=tokens)
    if december:
        link = "r:main"
        observed = dict(row.split("|") for row in read("""
            select laplace_text(p.child), a.tokens
            from laplace_above(array[laplace_text_id(:'link')],1,100) h
            join attestation a on a.claim=h.entity and a.witness=:'root'::blake3
            cross join lateral laplace_constituents(array[h.entity]) p
            where p.ordinal=2
        """, link=link, root=witness))
        for relation, macro in (("defines label", "label"), ("references label", "ref")):
            count = raw.count(f"\\{macro}{{{link}}}".encode())
            if count < 1 or observed.get(relation) != str(count):
                raise ValueError(f"{relation} mismatch for {link}: {observed} vs {count}")
        report["label"] = {link: observed}
        if args.roots and not args.legacy_without_pdf:
            report["math_environments"] = verify_displays(read, raw, witness)
        filename = "ExtendedRiemannHypothesis.lean"
        if f"\\texttt{{{filename}}}".encode() not in raw:
            raise ValueError("The manuscript no longer mentions the comparator filename")
        lean_index = files.index(f"lean/ComparatorChallenges/{filename}") + 1
        lean_file = child(collection, lean_index)
        shared = one("select laplace_text_id(:'filename')", filename=filename)
        found = dict(line.split("|") for line in read("""
            select entity, hops from laplace_above(array[:'shared'::blake3],15,1500)
            where entity in (:'lean'::blake3, :'syntax'::blake3, :'paper'::blake3)
        """, shared=shared, lean=lean_file, syntax=syntax, paper=file_id))
        if set(found) != {lean_file, syntax, file_id}:
            raise ValueError(f"Missing filename intersection {found}")
        report["filename_intersection"] = dict(handle=shared, lean_file=lean_file, hops=found)

    # Identical names must not transfer a proof body or placeholder between
    # declarations. Check the predicate, argument order and witness at both hops.
    names = read("""
        select distinct s.child
        from laplace_above(array[laplace_id('riemannHypothesis')],1,1000) h
        join attestation a on a.claim=h.entity and a.witness=:'root'::blake3
        cross join lateral laplace_constituents(array[h.entity]) s
        cross join lateral laplace_constituents(array[h.entity]) p
        cross join lateral laplace_constituents(array[h.entity]) o
        where s.ordinal=1 and p.ordinal=2 and o.ordinal=3
          and laplace_text(p.child)='declared identifier' and o.child=laplace_id('riemannHypothesis')
    """, root=witness)
    if not names:
        raise ValueError("No witnessed declaration of riemannHypothesis")
    evidence = read("""
        select json_build_array(s.child::text, laplace_text(p.child), laplace_text(o.child))
        from laplace_above(:'ids'::blake3[],1,1000) h
        join attestation a on a.claim=h.entity and a.witness=:'root'::blake3
        cross join lateral laplace_constituents(array[h.entity]) s
        cross join lateral laplace_constituents(array[h.entity]) p
        cross join lateral laplace_constituents(array[h.entity]) o
        where s.ordinal=1 and s.child=any(:'ids'::blake3[]) and p.ordinal=2 and o.ordinal=3
          and laplace_text(p.child) in ('implemented by','contains sorry placeholder')
    """, root=witness, ids="{" + ",".join(names) + "}")
    bodies, placeholders = {}, set()
    for line in evidence:
        subject, predicate, value = json.loads(line)
        if predicate == "implemented by":
            if subject in bodies:
                raise ValueError(f"Conflicting implementations for {subject}")
            bodies[subject] = value
        elif value == "sorry":
            placeholders.add(subject)
    if december:
        examples = [
            ("lean/ComparatorChallenges/ExtendedRiemannHypothesis.lean", ":= by\n  sorry", True),
            ("lean/OAI/NumberTheory/ExtendedRiemannHypothesis/Main.lean",
             ":=\n  CriticalLine.riemannHypothesis dedekindZeta_criticalLine", False)]
    else:
        examples = [("lean/src/Main.lean", ":= rhOfAll", False)]
    report["declarations"] = []
    for path, body, expected_placeholder in examples:
        content = (root / path).read_text(encoding="utf-8")
        if not re.search(r"^theorem riemannHypothesis [^\n]*?" + re.escape(body) + "$", content, re.M):
            raise ValueError(f"Expected declaration missing in {path}")
        matches = [subject for subject, value in bodies.items() if value == body]
        if len(matches) != 1 or (matches[0] in placeholders) != expected_placeholder:
            raise ValueError(f"Implementation or placeholder mismatch for {path}")
        expected_file = file_id if path == focus.relative_to(root).as_posix() else child(collection, files.index(path) + 1)
        distance = one("""
            select hops from laplace_above(array[:'subject'::blake3], 12, 1500)
            where entity=:'file'::blake3
        """, subject=matches[0], file=expected_file)
        report["declarations"].append(dict(file=path, subject=matches[0], body=body,
                                           placeholder=expected_placeholder, hops=int(distance)))

    # A common spelling is a candidate. Require the ordered reference on the
    # caller and an actual declaration in the expected target file. Include
    # the intermediate import files for the November example.
    caller = report["declarations"][-1]
    ident = "dedekindZeta_criticalLine" if december else "rhOfAll"
    target = caller["file"] if december else "lean/src/Supplements/Kernels/MainTheorems.lean"
    target_source = (root / target).read_text(encoding="utf-8")
    if ident not in caller["body"] or not re.search(r"^theorem " + ident + r"\s*:", target_source, re.M):
        raise ValueError(f"Missing source evidence for {ident}")
    # Prove the occurrence from the retained syntax path, without using
    # a 'referenced identifier' assertion. Check the declaration's name and
    # body in that same physicality. A sibling use cannot satisfy this test.
    caller_file = child(collection, files.index(caller["file"]) + 1)
    ast = child(child(child(caller_file, 1), 2), 2)
    use = one("""
        with parts as materialized (
            select parent,ordinal,child,depth
            from laplace_below(array[:'ast'::blake3],3)
        )
        select top.ordinal,top.child,b.ordinal,b.child,token.ordinal,token.child
        from parts top
        join parts n on n.parent=top.child and n.depth=2
        join parts b on b.parent=top.child and b.depth=2
        join parts token on token.parent=b.child and token.depth=3
        where top.depth=1 and n.child=laplace_id('riemannHypothesis')
          and b.ordinal>n.ordinal and token.child=laplace_id(:'ident')
          and laplace_text(b.child)=:'body'
    """, ast=ast, ident=ident, body=caller["body"])
    at, declaration, body_at, implementation, token_at, handle = use.split("|")
    refs = read("""
        with parts as materialized (
            select p.entity, p.ordinal, p.child
            from laplace_constituents(array(
                select h.entity from laplace_above(array[:'handle'::blake3],1,10000) h
                join attestation a on a.claim=h.entity and a.witness=:'root'::blake3 and a.games>0
            )) p
        )
        select s.child, p.entity
        from parts s join parts p on p.entity=s.entity join parts o on o.entity=s.entity
        where s.ordinal=1 and p.ordinal=2 and o.ordinal=3 and o.child=:'handle'::blake3
          and p.child=laplace_text_id('declared identifier')
    """, handle=handle, root=witness)
    decls = [row.split("|") for row in refs]
    target_file = child(collection, files.index(target) + 1)
    matched = [e for e in decls if read("""
        select 1 from laplace_above(array[:'s'::blake3],12,1500) where entity=:'f'::blake3
    """, s=e[0], f=target_file)]
    if len(matched) != 1:
        raise ValueError(f"Missing or ambiguous declaration in {target}: {matched}")
    report["identifier"] = dict(name=ident, handle=handle, caller=caller["subject"],
                                syntax=ast, declaration_syntax=declaration, body=implementation,
                                ordinals=[int(at), int(body_at), int(token_at)],
                                declaration=matched[0][1], target=matched[0][0],
                                file=target, file_id=target_file)
    # Read the actual testimony for the matched declaration, independently
    # of the syntax traversal. Preserve the distinction between a witness's
    # contribution and the standing, which can include other readings.
    testimony = read("""
        with parts as materialized (
            select entity, ordinal, child from laplace_constituents(array(
                select h.entity from laplace_above(array[:'subject'::blake3],1,1000) h
            ))
        )
        select json_build_object('claim',s.entity::text,'predicate',laplace_text(p.child),
               'object',laplace_text(o.child),'games',a.games,'tokens',a.tokens,'matches',c.matches)
        from parts s join parts p using (entity) join parts o using (entity)
        join attestation a on a.claim=s.entity and a.witness=:'witness'::blake3 and a.games>0
        left join consensus c on c.claim=a.claim
        where s.ordinal=1 and p.ordinal=2 and o.ordinal=3 and s.child=:'subject'::blake3
        order by s.entity
    """, subject=caller["subject"], witness=witness)
    claims = [json.loads(row) for row in testimony]
    pairs = {(row["predicate"], row["object"]) for row in claims}
    required = {("declared identifier", "riemannHypothesis"), ("implemented by", caller["body"])}
    if not required <= pairs or any(row["matches"] is None for row in claims):
        raise ValueError(f"Missing declaration evidence or standing for {caller['file']}: {claims}")
    occurrence_votes = [row for row in claims if row["predicate"] == "referenced identifier"]
    if args.roots and occurrence_votes and not expected["relations"].get("referenced identifier"):
        raise ValueError(f"Unexpected lexical testimony for {caller['file']}: {occurrence_votes}")
    report["caller_testimony"] = claims
    if not december:
        chain = ["Main", "Supplements.Kernels.MainTheoremsAll", "Supplements.Kernels.MainTheoremsCritical",
                 "Supplements.Kernels.MainTheorems"]
        imports = []
        for start, end in zip(chain, chain[1:]):
            path = "lean/src/" + start.replace(".", "/") + ".lean"
            text = (root / path).read_text(encoding="utf-8")
            if "import " + end not in text.splitlines():
                raise ValueError(f"{path} does not import {end}")
            file_handle = child(collection, files.index(path) + 1)
            claim = one("""
                select distinct h.entity from laplace_above(array[laplace_id(:'module')],1,1000) h
                join attestation a on a.claim=h.entity and a.witness=:'root'::blake3
                cross join lateral laplace_constituents(array[h.entity]) p
                cross join lateral laplace_constituents(array[h.entity]) o
                where p.ordinal=2 and p.child=laplace_text_id('imported module')
                  and o.ordinal=3 and o.child=laplace_id(:'module')
                  and exists (select from laplace_above(array[h.entity],8,1500) where entity=:'file'::blake3)
            """, module=end, root=witness, file=file_handle)
            imports.append(dict(file=path, module=end, claim=claim))
        report["imports"] = imports
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
