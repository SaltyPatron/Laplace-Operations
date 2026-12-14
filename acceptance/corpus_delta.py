"""Compare the selected proof and actual outputs in read-only corpus trials."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re


def outcome(case):
    text = bool(case.get("text") or case.get("trace"))
    if case["work"]["truncated"]:
        return "truncated_with_output" if text else "truncated"
    if case["passed"]:
        return "verified_answer" if text else "verified_abstention"
    if text:
        return "unverified_answer" if case.get("matched") else "incorrect_output"
    if case["disposition"].startswith("abstained:"):
        return "missing_answer" if case["expected"] is not None else "unverified_abstention"
    return "unresolved"


def contributions(case, sources):
    """Keep signed testimony and shared ancestry distinct from answer credit."""
    claims = defaultdict(set)
    families = defaultdict(set)
    exclusive = defaultdict(set)
    for claim, rows in case["support"].items():
        owners = set()
        for row in rows:
            source = sources.get(row["witness"], {}).get("source", "outside-selection")
            claims[source].add(claim)
            families[source].add(row["lineage"])
            owners.add(source)
        if len(owners) == 1:
            exclusive[next(iter(owners))].add(claim)
    return {name: dict(claims=sorted(values), sole_source=sorted(exclusive[name]),
                       lineages=sorted(families[name])) for name, values in sorted(claims.items())}


def stages(case):
    """The first recorded difference is observable, not necessarily causal."""
    def fields(row, *keys):
        return tuple(row.get(k) for k in keys)
    roles = case["occurrences"]
    binding = case.get("binding") or {}
    yield "decomposition", [fields(o, "index", "id", "tier", "offset", "length", "sentence") for o in roles]
    yield "frequency", [fields(o, "exact_probed", "exact_df", "claim_saturated", "info_bits", "salience") for o in roles]
    yield "resolution", [fields(o, "role_id", "role_claim", "role_confidence", "weight") for o in roles]
    yield "focus", fields(binding, "focus", "focus_claim", "clauses")
    yield "analysis", fields(binding, "parsed", "analyses")
    yield "frames", fields(binding, "senses", "slots", "predicates", "templates", "premises", "questions")
    yield "alignment", fields(binding, "mapping_edges", "mapping_claims", "role_paths", "class_pairs")
    yield "binding", binding
    yield "frontier", fields(case.get("frontier") or {}, "cells", "occurrences")
    yield "grounding", case.get("grounding")
    yield "selection", (case["trace"], case["obligations"])
    yield "realization", fields(case, "text", "disposition", "decision_id")
    yield "testimony", case["support"]
    yield "verification", outcome(case)


def compare_case(number, before, after, removed, sources):
    for field in ("prompt", "prompt_id", "expected", "expected_index", "firmware_id", "program_id"):
        if before.get(field) != after.get(field):
            raise ValueError(f"Comparison changed {field} in case {number}")
    first = next((name for (name, a), (_, b) in zip(stages(before), stages(after)) if a != b), None)
    a, b = before["support"], after["support"]
    prior = {row["witness"]: row["lineage"] for rows in a.values() for row in rows
             if row["witness"] in removed}
    retained = {row["lineage"] for rows in b.values() for row in rows}
    lost = {k for k, rows in a.items() if rows and all(t["witness"] in removed for t in rows)}
    affected = {k for k, rows in a.items() if any(t["witness"] in removed for t in rows)}
    return dict(case=number, before=outcome(before), after=outcome(after), first_difference=first,
                output_changed=before["text"] != after["text"], binding_changed=before.get("binding") != after.get("binding"),
                withheld_testimony=sorted(affected), all_testimony_withheld=sorted(lost),
                selected_claims_dropped=sorted(a.keys() - b.keys()), selected_claims_added=sorted(b.keys() - a.keys()),
                changed_testimony=sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
                withheld_sources=sorted({sources[key]["source"] for key in prior}),
                retained_shared_lineages=sorted(set(prior.values()) & retained),
                work_delta={k: after["work"][k] - before["work"][k]
                            for k in ("db_probes", "rows_scanned", "hops", "tokens_out", "wall_us")
                            if k in before["work"] and k in after["work"]})


def delta(numbers, before, after, scope, ids, sources):
    if len(before) != len(numbers) or len(after) != len(numbers):
        raise ValueError("Incomplete case set")
    if ids is not None and not set(ids).issubset(scope):
        raise ValueError("Comparison widened baseline scope")
    removed = set(scope) - set(ids) if ids is not None else set()
    return [compare_case(i, a, b, removed, sources) for i, a, b in zip(numbers, before, after)]


def analyze(records, plan=None):
    """Re-read saved observations, including old receipts without precomputed effects."""
    inputs, baseline, *trials = records
    if inputs["event"] != "inputs" or baseline["event"] != "baseline":
        raise ValueError("Expected inputs and a baseline")
    sources, numbers = inputs["sources"], inputs["case_numbers"]
    scope, before = baseline["scope"], baseline["cases"]
    if not scope or set(scope) - sources.keys() or len(set(scope)) != len(scope) or len(before) != len(numbers):
        raise ValueError("Missing baseline witnesses or cases")
    catalog = inputs.get("catalog", {})
    revision = (inputs.get("revisions") or {}).get("Laplace-Engine")
    if plan and (inputs["host"].lower() != plan["host"].lower() or not revision or
                 revision != plan["release"] or plan.get("candidate")):
        raise ValueError("Planning and inference must use the same installed host and revision")
    if plan and any(catalog.get(name) != selected for name, selected in plan.get("selections", {}).items()):
        raise ValueError("Planning and inference used different corpus selections")
    table = {}
    for name in sorted(set(catalog) | {v["source"] for v in sources.values()}):
        registered = sorted(k for k, row in sources.items() if row["source"] == name)
        declared = catalog.get(name, {})
        table[name] = dict(purpose=declared.get("purpose"), declared_release=declared.get("release"),
                           plan=(plan or {}).get("planned", {}).get(name), registered=registered,
                           selected=sorted(set(registered) & set(scope)), selected_claims={}, trials=[])
    for number, case in zip(numbers, before):
        for name, support in contributions(case, sources).items():
            if name not in table:
                raise ValueError("Unmapped scoped testimony")
            table[name]["selected_claims"][number] = support
    results = []
    repeated = False
    for run in [baseline, *trials]:
        kind = run["event"]
        if repeated:
            raise ValueError("Comparison continued after the baseline repeat")
        if kind not in ("baseline", "unscoped", "incomplete", "omit", "repeat"):
            raise ValueError("Unknown trial kind")
        omit = set(run["omit"])
        expected = {w for w in scope if sources[w]["source"] not in omit}
        if kind == "unscoped":
            if run["scope"] is not None or omit:
                raise ValueError("Unscoped trial declared a filter")
        elif (not expected or sorted(expected) != run["scope"] or
              (kind in ("baseline", "repeat") and omit) or
              omit != {sources[w]["source"] for w in set(scope) - expected}):
            raise ValueError("Recorded witness set differs from requested omission")
        if kind == "incomplete":
            results.append(dict(kind=kind, omit=sorted(omit), error=run["error"]))
            continue
        for case in run["cases"]:
            if kind != "unscoped" and any(t["witness"] not in expected
                                            for rows in case["support"].values() for t in rows):
                raise ValueError("Out-of-scope testimony in saved comparison")
        if kind == "baseline":
            continue
        if kind == "repeat":
            def decisions(cases):
                return [{k: v for k, v in c.items() if k != "work"} for c in cases]
            if decisions(before) != decisions(run["cases"]):
                raise ValueError("Recorded baseline failed to reproduce")
            repeated = True
            continue
        changes = delta(numbers, before, run["cases"], scope, run["scope"], sources)
        if kind == "omit":
            for name in omit:
                table[name]["trials"].append(dict(withheld_together=sorted(omit),
                    changed_output=[c["case"] for c in changes if c["output_changed"]],
                    lost_verification=[c["case"] for c in changes if c["before"].startswith("verified_")
                                       and not c["after"].startswith("verified_")]))
        results.append(dict(kind=kind, omit=sorted(omit), cases=changes))
    return dict(host=inputs["host"], engine=inputs["engine"], revision=revision, suite=inputs["suite"],
                reproduced=repeated, sources=table, trials=results)


def validate_scope(scope):
    """Only send public recipe identifiers and witness/lineage handles to the other installation."""
    if set(scope) != {"schema", "witnesses"} or scope["schema"] != "laplace.witness-scope/v1":
        raise ValueError("Unknown witness scope")
    rows = scope["witnesses"]
    if not isinstance(rows, dict) or not rows:
        raise ValueError("No common witnesses")
    for witness, row in rows.items():
        if (not isinstance(row, dict) or set(row) != {"source", "lineage"} or
                not re.fullmatch("[0-9a-f]{32}", witness) or
                not re.fullmatch("[0-9a-f]{32}", row["lineage"]) or
                not re.fullmatch("[a-z0-9-]+", row["source"])):
            raise ValueError("Invalid scope entry")
    return rows


def common_scope(left, right):
    """Intersect the baselines, never implicitly broaden an earlier selection."""
    for records in (left, right):
        analyze(records)
    a, b = left[0]["sources"], right[0]["sources"]
    ids = sorted(set(left[1]["scope"]) & set(right[1]["scope"]))
    if any(a[key] != b[key] for key in ids):
        raise ValueError("The same witness has conflicting source or lineage metadata")
    scope = dict(schema="laplace.witness-scope/v1", witnesses={key: a[key] for key in ids})
    validate_scope(scope)
    return scope


def trial_summary(left, right):
    """Report agreement on each observable independently of matching rendered text."""
    pairs = list(zip(left, right, strict=True))

    def matches(key):
        return sum(a.get(key) is not None and a[key] == b.get(key) for a, b in pairs)

    def probes(cases):
        counts = [c["work"].get("db_probes") for c in cases]
        return sum(counts) if None not in counts else None

    return dict(matching_text=matches("text"), matching_decision_ids=matches("decision_id"),
                matching_dispositions=matches("disposition"), matching_support=matches("support"),
                matching_traces=matches("trace"), matching_obligations=matches("obligations"),
                db_probes=[probes(left), probes(right)])


def compare_installed(left, right):
    """Compare actual decisions. Physical paths and global frequencies can differ even with shared testimony."""
    common = common_scope(left, right)["witnesses"]
    a, b = left[0], right[0]
    for key in ("suite", "case_numbers", "seed", "firmware", "highway"):
        if a.get(key) is None or a[key] != b.get(key):
            raise ValueError(f"Different or missing input: {key}")
    for key in ("Laplace-Engine", "Laplace-Native"):
        rev = (a.get("revisions") or {}).get(key)
        if not rev or rev != (b.get("revisions") or {}).get(key):
            raise ValueError(f"Different or missing revision: {key}")
    for key in ("tier0", "highway", "extension", "pg"):
        if not a["server"].get(key) or a["server"][key] != b["server"][key]:
            raise ValueError(f"Different server input: {key}")
    if len(left) != len(right):
        raise ValueError("Different trial counts")
    trials = []
    for x, y in zip(left[1:], right[1:]):
        if x["event"] not in ("baseline", "omit", "repeat") or (x["event"], x["omit"]) != (y["event"], y["omit"]):
            raise ValueError("Expected matching complete scoped trials")
        if x["scope"] != y["scope"] or not set(x["scope"]).issubset(common):
            raise ValueError("Witness populations differ. Run both clients with the common scope.")
        if [c["policy"] for c in x["cases"]] != [c["policy"] for c in y["cases"]]:
            raise ValueError("Effective turn policies differ")
        changes = delta(a["case_numbers"], x["cases"], y["cases"], x["scope"], y["scope"], common)
        trials.append(dict(kind=x["event"], omit=x["omit"], cases=changes,
                           **trial_summary(x["cases"], y["cases"]),
                           matching_recorded_stages=sum(c["first_difference"] is None for c in changes)))
    return dict(hosts=[a["host"], b["host"]], revision=a["revisions"]["Laplace-Engine"],
                scope=common, trials=trials)


def subtitle_coverage(plan, report):
    """Count aligned lines in packages left out of this installed plan, once per pair."""
    if (not plan or plan.get("candidate") or plan.get("host", "").lower() != "hart-server" or
            report.get("host", "").lower() != plan["host"].lower() or
            not plan.get("release") or report["revisions"].get("Laplace-Engine") != plan["release"]):
        raise ValueError("OPUS verification requires the matching installed staging plan")
    row = plan["planned"]["opensubtitles"]
    if "uncovered_paths" not in row:
        raise ValueError("Run corpus_plan.py with --file-decisions")
    uncovered = {path for path in row["uncovered_paths"] if path.endswith(".txt.zip")}
    counts = defaultdict(dict)
    for pair, observation in report["pairs"].items():
        path = f"OpenSubtitles/{pair}.txt.zip"
        if path not in uncovered:
            continue
        archive, files = observation["archive"], observation["extracted"]
        sides = set(pair.split("-"))
        if len(sides) != 2 or "" in sides or sides != archive.keys() or (files and sides != files.keys()):
            raise ValueError(f"Missing alignment side for {pair}")
        for group in (archive, files):
            if not group:
                continue
            if any(not re.fullmatch("[0-9a-f]{64}", side.get("sha256", "")) or
                   type(side.get("lines")) is not int or side["lines"] <= 0
                   for side in group.values()) or len({side["lines"] for side in group.values()}) != 1:
                raise ValueError(f"Expected verified aligned streams for {pair}")
        status = ("identical" if archive == files else "different") if files else "archive_only"
        if observation["status"] != status:
            raise ValueError(f"Inconsistent comparison for {pair}")
        counts[status][pair] = next(iter(archive.values()))["lines"]
        uncovered.remove(path)
    if uncovered:
        raise ValueError("Unverified OPUS packages in the installed plan")
    return {status: dict(pairs=pairs, line_pairs=sum(pairs.values())) for status, pairs in counts.items()}


def read_records(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path, help="JSONL from corpus_effect.py")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", type=Path, help="Matching installed output from corpus_plan.py")
    mode.add_argument("--common-scope", type=Path, help="Second receipt set to intersect for --scope-file")
    mode.add_argument("--compare", type=Path, help="Second receipt set from the same scoped trials")
    parser.add_argument("--subtitles", type=Path, help="Verified OPUS pairs for a staging --plan with file decisions")
    args = parser.parse_args()
    if args.subtitles and not args.plan:
        parser.error("--subtitles requires --plan")
    rows = read_records(args.receipts)
    if args.common_scope:
        result = common_scope(rows, read_records(args.common_scope))
    elif args.compare:
        result = compare_installed(rows, read_records(args.compare))
    else:
        plan = json.loads(args.plan.read_text(encoding="utf-8")) if args.plan else None
        result = analyze(rows, plan)
        if args.subtitles:
            pairs = json.loads(args.subtitles.read_text(encoding="utf-8-sig"))
            result["sources"]["opensubtitles"]["uncovered_archives"] = subtitle_coverage(plan, pairs)
    print(json.dumps(result, sort_keys=True))
