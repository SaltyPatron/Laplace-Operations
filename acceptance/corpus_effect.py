"""Compare a fixed turn suite across explicit witness selections on a populated installation.

Example: python acceptance/corpus_effect.py --omit propbank --omit semlink,predicate-matrix
Each --omit creates a separate comparison. Only read-only, stateless turns run.
"""
import argparse
from fnmatch import fnmatchcase
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import sys

from corpus_plan import read_list
from corpus_delta import contributions, delta, outcome, validate_scope
from installed_parity import OPS, cache_fingerprints, linux, linux_files
from role_evidence import (CASES, JAPANESE, VARIANTS, binding_claims, desktop, read_claims,
                           read_turn, run, sha256, turn_context, verify_steps)


def disambiguate(query, recipes, ambiguous):
    """Shared display names require file evidence from every occurrence."""
    if not ambiguous:
        return {}
    if not all(re.fullmatch("[0-9a-f]{32}", w) for w in ambiguous):
        raise ValueError("Invalid witness identifier")
    witnesses = ",".join(f"'{w}'::blake3" for w in ambiguous)
    rows = query(f"""
        WITH roots AS MATERIALIZED (
          SELECT w.entity AS witness, (laplace_parts(w.path))[2] AS tree
            FROM physicality w WHERE w.entity IN ({witnesses})),
        refs AS MATERIALIZED (
          SELECT r.witness, m.ref, m.ordinal
            FROM roots r JOIN physicality p ON p.entity=r.tree
            CROSS JOIN LATERAL unnest(
              CASE WHEN laplace_mask256_has_value(p.mask,'kind','file')
                   THEN ARRAY[r.tree] ELSE laplace_parts(p.path) END
            ) WITH ORDINALITY m(ref,ordinal)),
        batches AS (
          SELECT array_agg(DISTINCT ref) AS ids FROM refs
          GROUP BY get_byte(blake3_send(ref),0)),
        metadata AS MATERIALIZED (
          SELECT f.entity, f.filename FROM batches b
          CROSS JOIN LATERAL laplace_file_metadata(b.ids) f)
        SELECT coalesce(json_agg(json_build_array(witness::text,names)), '[]')
          FROM (SELECT r.witness, json_agg(m.filename ORDER BY r.ordinal) AS names
                  FROM refs r LEFT JOIN metadata m ON m.entity=r.ref
                  GROUP BY r.witness) s""")
    names_by_id = dict(rows)
    patterns = {}
    result = {}
    for witness, candidates in ambiguous.items():
        names = names_by_id.get(witness)
        if not names or not all(names):
            raise ValueError(f"Missing file evidence for {witness}")
        matches = []
        for name in candidates:
            if name not in patterns:
                patterns[name] = [pat for path in (recipes / name).glob("*.recipe")
                                  for pat in re.findall(r"^match (\S+)$", path.read_text(encoding="utf8"), re.M)]
            if all(any(fnmatchcase(f, pat) for pat in patterns[name]) for f in names):
                matches.append(name)
        result[witness] = matches
    return result


def registry(query, recipes):
    labels = {}
    for row in read_list():
        if row["purpose"] == "local":
            continue
        source = row["source"]
        path = recipes / source / "source"
        if not path.is_file():
            continue
        for label in re.findall(r"^witness (.+)$", path.read_text(encoding="utf8"), re.M):
            labels.setdefault(label, []).append(source)
    rows = query("""SELECT coalesce(json_agg(json_build_array(name,witness::text,lineage::text)
                   ORDER BY witness), '[]') FROM laplace_witnesses_named()""")
    resolved = disambiguate(query, recipes, {w: labels[name] for name, w, _ in rows
                                             if len(labels.get(name, [])) > 1})
    result = {}
    for name, witness, lineage in rows:
        if name not in labels:
            continue
        candidates = resolved.get(witness, labels[name])
        if len(candidates) != 1 or witness in result:
            raise ValueError(f"Ambiguous source mapping for {name}")
        result[witness] = dict(source=candidates[0], lineage=lineage or witness)
    return result


def selected_sources(sources, scope):
    if scope is None:
        return sources
    selected = validate_scope(scope)
    if any(sources.get(key) != row for key, row in selected.items()):
        raise ValueError("Missing or changed registered witness in requested scope")
    return selected


def scopes(sources, selected, omissions):
    registered = {row["source"] for row in sources.values()}
    base = set(selected or registered)
    if base - registered:
        raise ValueError(f"Unregistered selection {sorted(base - registered)}")
    if not base:
        raise ValueError("No registered sources")
    for group in [[]] + omissions:
        omit = set(group)
        if omit - base or not base - omit or len(omit) != len(group):
            raise ValueError(f"Invalid omission {group}")
        yield sorted(omit), sorted(k for k, row in sources.items() if row["source"] in base - omit)


def database_signature(query):
    return query("""SELECT json_build_object(
               'database',current_database(), 'pg',current_setting('server_version_num'),
               'extension',extversion, 'scoped_reader',p.probin,
               'tier0',laplace_fingerprint(), 'highway',laplace_highway_fingerprint())
           FROM pg_extension e JOIN pg_proc p
             ON p.oid='laplace_standings_scoped(blake3[],blake3[])'::regprocedure
           WHERE e.extname='laplace'""")


def probe(engine, env, conn, cases, ids, watch=None):
    result = []
    options = ["--witness-ids", ",".join(ids)] if ids is not None else []
    if watch:
        options += ["--watch-ids", ",".join(watch)]
    for prompt, expected, ordinal in cases:
        lines = run([str(engine), "turn", "-d", conn, "--read", "--firmware", env["LAPLACE_FIRMWARE"],
                     "--as", "transfer-check", "--session", "stateless", "--seed", "1",
                     *options, "--receipt-stdout", "--", prompt], env)
        events = [json.loads(line) for line in lines.splitlines()]
        case = dict(prompt=prompt, expected=expected)
        read_turn(case, events, ordinal)
        if watch:
            case["watch"] = [event for event in events if event["event"] == "watch"]
            if not case["watch"] or any(sorted(watch) != sorted(e["id"] for e in event["entries"])
                                        for event in case["watch"]):
                raise ValueError("Missing or incomplete candidate trace")
        policy = case["policy"]
        if policy["scoped"] != (ids is not None) or (ids is not None and policy["scope_count"] != len(ids)):
            raise ValueError("Engine did not apply the selected scope")
        case["work"], = [e for e in events if e["event"] == "work"]
        result.append(case)
    return result


def evaluate(cases, query, ids, sources):
    claims = read_claims(query, cases, ids)
    for case in cases:
        if case["disposition"].startswith("truncated:") and not case["work"]["truncated"]:
            raise ValueError("Truncated disposition disagrees with work counters")
        selected = binding_claims(case["binding"]) | {s[key] for s in case["trace"]
                                                       for key in ("claim_id", "lexical_source_claim") if s.get(key)}
        support = {claim: claims.get(claim, {}).get("testimony") or [] for claim in sorted(selected)}
        if ids is not None and any(not rows or any(t["witness"] not in ids for t in rows) for rows in support.values()):
            raise ValueError("Selected evidence has no in-scope testimony")
        case["support"] = support
        counts = Counter()
        for rows in support.values():
            counts.update({sources[t["witness"]]["source"] if t["witness"] in sources else "outside-selection"
                           for t in rows})
        case["support_by_source"] = dict(sorted(counts.items()))
        case["contributions"] = contributions(case, sources)
        case["proof"] = verify_steps(case, claims) if case["trace"] else None
        case["passed"] = bool(case["matched"] and not case["work"]["truncated"] and
                              (case["proof"] if case["expected"] is not None else not case["trace"]))
        case["outcome"] = outcome(case)
    return dict(cases=cases, unsafe_outputs=[i for i, c in enumerate(cases)
                if not c["passed"] and (c.get("text") or c.get("trace"))], passed=sum(c["passed"] for c in cases),
                answered=sum(c["passed"] and c["expected"] is not None for c in cases),
                abstained=sum(c["passed"] and c["expected"] is None for c in cases),
                truncated=sum(bool(c["work"]["truncated"]) for c in cases))


def signature(cases):
    return [(c["prompt_id"], c["firmware_id"], c["program_id"], c["policy"]["fan"],
             c["policy"]["hops"]) for c in cases]


def installed_reader(config, args):
    """Run the shipped CLI paired with an application or a retained operator release.
    Keep the operator's read-only database selection. No web credentials or app writes.
    """
    mode = getattr(args, "reader", None)
    if not mode:
        return
    if args.candidate:
        raise ValueError("A build candidate cannot also be an installed reader")
    if mode == "product" and args.host:
        prefix = config["prefix"]
        root = prefix / "app"
        share = prefix / "share/laplace"
        config.update(engine=root / "laplace", share=share,
                      connection={"LD_LIBRARY_PATH": str(prefix / "lib")},
                      revisions={"Laplace": (root / ".laplace-source-revision").read_text().strip()},
                      abi=root / "liblaplace_engine_abi.so",
                      artifacts={"tier0": share / "tier0.bin", "flags": share / "tier0.flags",
                                 "highway": share / "highway.bin"})
        return
    if args.host or not args.release_root:
        raise ValueError("Use --release-root with a local IIS web directory or retained client package")
    root = args.release_root.resolve(strict=True)
    if mode == "product":
        active = json.loads((root / "active.json").read_text(encoding="utf-8-sig"))["revision"]
        if not re.fullmatch("[a-f0-9]{64}", active):
            raise ValueError("Invalid IIS release selector")
        root = root / "releases" / active
        manifest = json.loads((root / "iis-package.json").read_text(encoding="utf-8-sig"))
        if manifest["revision"] != active:
            raise ValueError("Unexpected IIS package")
        files = {Path(f["path"]).as_posix(): f["sha256"].lower() for f in manifest["files"]}
        share = root / "share/laplace"
        config.update(engine=root / "laplace.exe", share=share, abi=root / "laplace_engine_abi.dll",
                      revisions={"Laplace": manifest["source_revision"]},
                      artifacts={"tier0": share / "tier0.bin", "flags": share / "tier0.flags",
                                 "highway": (share / "tier0.highway" if (share / "tier0.highway").is_file()
                                             else share / "highway.bin")})
    else:
        manifest = json.loads((root / "package.json").read_text(encoding="utf-8-sig"))
        files = manifest["files"]
        share = root / "share"
        config.update(engine=root / "bin/laplace.exe", share=share, revisions=manifest["revisions"],
                      artifacts={"tier0": share / "prepared/tier0.bin", "flags": share / "prepared/tier0.flags",
                                 "highway": share / "prepared/tier0.highway"})
    for path in [config["engine"], share / "firmware/program.firmware", *config["artifacts"].values(),
                 *([config["abi"]] if "abi" in config else [])]:
        if files.get(path.relative_to(root).as_posix()) != sha256(path):
            raise ValueError(f"Installed package mismatch for {path.name}")


def verified_target(args):
    config = linux(args.host) if args.host else desktop()
    installed_reader(config, args)
    if args.candidate:
        config["share"] = config["engine"].parent.parent / "share"
        config["engine"] = args.candidate.resolve(strict=True)
        config["firmware"] = Path(__file__).resolve().parents[2] / "Laplace-Engine/firmware/program.firmware"
        config.pop("revisions", None)
    engine, share, env, conn, query = turn_context(config)
    server = database_signature(query)
    if server["database"] != config["db"] or int(server["pg"]) // 10000 != 18:
        raise ValueError("Expected PostgreSQL 18 on the declared database")
    actual = cache_fingerprints(str(engine), env)
    if actual != (server["tier0"], server["highway"]):
        raise ValueError(f"Engine and PostgreSQL cache generations differ: client {actual}, "
                         f"server {(server['tier0'], server['highway'])}")
    return config, engine, share, env, conn, query, server


def remote(host, script="acceptance/corpus_effect.py", scope=None):
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    files = ["acceptance/corpus_effect.py", "acceptance/role_evidence.py", "acceptance/corpus_plan.py", "acceptance/corpus_delta.py",
             "corpus-v1.tsv", *linux_files(host)]
    if script not in files:
        files.append(script)
    inputs = list(package("Laplace-Operations", OPS, files))
    if scope is not None:
        validate_scope(scope)
        inputs.append(("Laplace-Operations/selected-scope.json", json.dumps(scope).encode()))
    job = execute(host, inputs,
                  ["python3", "-B", script, "--worker", *sys.argv[1:]], capture=False, timeout=None)
    return job.returncode


def target_options(parser):
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--candidate", type=Path)
    mode.add_argument("--host", choices=["hart-server", "hart-cloud"], help="Run on the installed Linux client")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target_options(parser)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--only", nargs="+", help="Registered recipe names to use for the baseline")
    selection.add_argument("--scope-file", type=Path, help="Exact witness intersection from corpus_delta.py")
    parser.add_argument("--omit", action="append", default=[], help="Recipe or comma-separated group to withhold")
    parser.add_argument("--suite", choices=["transfer", "variants", "japanese"], default="transfer")
    parser.add_argument("--case", type=int, action="append", help="Run a one-based case number, repeatable")
    parser.add_argument("--compare-unscoped", action="store_true", help="Also measure the ordinary unfiltered read")
    args = parser.parse_args()
    scope = None
    if args.scope_file:
        path = Path("selected-scope.json") if args.worker else args.scope_file
        scope = json.loads(path.read_text(encoding="utf-8-sig"))
        validate_scope(scope)
    if args.host and not args.worker:
        return remote(args.host, scope=scope)
    if args.worker and not args.host:
        parser.error("The remote worker requires --host")
    config, engine, share, env, conn, query, server = verified_target(args)
    recipes = share / "recipes"
    sources = registry(query, recipes)
    baseline = selected_sources(sources, scope)
    choices = list(scopes(baseline, args.only, [x.split(",") for x in args.omit]))
    tests = [(p, e, None) for p, e in CASES]
    if args.suite == "japanese":
        tests = JAPANESE
    elif args.suite == "variants":
        tests.extend(VARIANTS)
    numbers = args.case or list(range(1, len(tests) + 1))
    if len(numbers) != len(set(numbers)) or not all(1 <= i <= len(tests) for i in numbers):
        parser.error(f"Expected distinct case numbers from 1 to {len(tests)}")
    tests = [tests[i-1] for i in numbers]
    catalog = {row["source"]: row for row in read_list()}
    print(json.dumps(dict(event="inputs", catalog=catalog, host=config["host"], database=config["db"], engine=sha256(engine),
                          server=server, revisions=config.get("revisions"), case_numbers=numbers,
                          firmware=sha256(Path(env["LAPLACE_FIRMWARE"])), highway=sha256(config["artifacts"]["highway"]),
                          suite=args.suite, seed=1, sources=sources)), flush=True)
    runs = [("baseline", *choices[0])]
    if args.compare_unscoped:
        runs.append(("unscoped", [], None))
    runs.extend(("omit", omit, ids) for omit, ids in choices[1:])
    if len(runs) > 1:
        runs.append(("repeat", *choices[0]))
    before = None
    incomplete = False
    for kind, omit, ids in runs:
        try:
            cases = probe(engine, env, conn, tests, ids)
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            if kind != "omit":
                raise
            incomplete = True
            failure = (f"process timed out at {error.timeout}s" if isinstance(error, subprocess.TimeoutExpired)
                       else str(error))
            print(json.dumps(dict(event="incomplete", omit=omit, scope=ids, error=failure)), flush=True)
            continue
        if registry(query, recipes) != sources:
            raise ValueError("Witness registry changed during comparison")
        if database_signature(query) != server:
            raise ValueError("Server or scoped reader changed during comparison")
        report = evaluate(cases, query, ids, sources)
        report["unsafe_outputs"] = [numbers[i] for i in report["unsafe_outputs"]]
        if report["truncated"] or report["unsafe_outputs"]:
            incomplete = True
        if before is None:
            before = cases
        elif signature(before) != signature(cases):
            raise ValueError("Inputs or program changed during comparison")
        else:
            report["effects"] = delta(numbers, before, cases, choices[0][1], ids, sources)
            report["changed"] = [i for i, a, b in zip(numbers, before, cases)
                                 if (a["text"], a["disposition"], a["passed"]) !=
                                    (b["text"], b["disposition"], b["passed"])]
        print(json.dumps(dict(event=kind, omit=omit, scope=ids, **report)), flush=True)
        if kind == "repeat" and (report["changed"] or
                any({k: v for k, v in a.items() if k != "work"} != {k: v for k, v in b.items() if k != "work"}
                    for a, b in zip(before, cases))):
            raise ValueError("Baseline failed to reproduce")
    return int(incomplete or not all(c["passed"] for c in before))


if __name__ == "__main__":
    sys.exit(main())
