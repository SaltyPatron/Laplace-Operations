"""Correlate a read-only Engine turn with the PG extension's per-partition counters.

Example: python audit/profile-turn.py --output turn.json "What is a dog?"
Select a packaged build with --engine /path/to/laplace or a managed CLI build
with --managed-cli /path/to/Laplace.Cli.dll. Uses the active client's
configuration unless LAPLACE_CONFIG is set. No changes to server logging.
Times include instrumentation. GIN and heap times are inside each probe.
Repeating a contract or proving that a set is empty can be necessary work.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


def fields(tokens):
    result = {}
    for token in tokens:
        name, value = token.split("=", 1)
        if value.isdecimal():
            value = int(value)
        elif re.fullmatch(r"\d+\.\d+", value):
            value = float(value)
        result[name] = value
    return result


def operator(words):
    if words[:2] in (["GIN", "join"], ["GIN", "stream"], ["covering", "index-only"],
                     ["GIN", "counts"], ["posting", "pages"], ["posting", "pairs"]):
        return dict(kind=" ".join(words[:2]), relation=words[2], **fields(words[3:]))
    if words[:3] == ["B-tree", "read", "stream"]:
        return dict(kind="B-tree stream", relation=words[3], **fields(words[4:]))
    if words[0] == "masked":
        return dict(kind="masked", relation=words[1], **fields(words[2:]))
    if words[:2] in (["GIN", "absence"], ["proof", "keys:"], ["posting", "statistics:"],
                     ["loss", "statistics:"], ["inline", "loss:"], ["local", "loss:"],
                     ["GIN", "replay"], ["ordered", "paths"]):
        return dict(kind=" ".join(words[:2]).rstrip(":"), detail=" ".join(words[2:]))
    if words[0] == "bitmap":
        return dict(kind="path bitmap", relation=words[1], **fields(words[2:]))
    if words[1] == "bitmap":
        return dict(kind="key bitmap", relation=words[0], **fields(words[2:]))
    if words[:3] == ["salience", "excluded", "claim"]:
        values = " ".join(words[3:]).replace("duplicate claims=", "duplicate_claims=")
        return dict(kind="excluded", **fields(values.split()))
    raise ValueError("Unknown PG operator record")


def summarize(probes):
    totals = Counter()
    for probe in probes:
        totals.update(calls=1, attempts=probe["attempts"], elapsed_ms=probe["elapsed_ms"],
                      rows=probe["rows"], empty=int(probe["rows"] == 0))
        if not probe["rows"]:
            totals.update(empty_ms=probe["elapsed_ms"])
        for op in probe["operations"]:
            kind = op["kind"]
            if kind == "GIN join":
                totals.update(pg_postings=op["nominations"])
                if not probe["rows"]:
                    totals.update(empty_postings=op["nominations"])
            elif kind == "path bitmap":
                totals.update(pg_gin_scans=op["scans"], pg_heap_visited=op["visited"],
                              pg_exact_pages=op["exact_pages"], pg_lossy_pages=op["lossy_pages"],
                              gin_ms=op["gin_ms"], heap_ms=op["heap_ms"])
            elif kind == "key bitmap":
                totals.update(bitmap_keys=op["keys"], bitmap_arrays=op["arrays"],
                              bitmap_hits=op["hits"], bitmap_exact_pages=op["exact_pages"],
                              bitmap_lossy_pages=op["lossy_pages"])
            elif kind == "GIN stream":
                totals.update(stream_blocks=op["blocks"])
            elif kind == "masked":
                totals.update(mask_streams=op["streams"], mask_batched=op["batched"],
                              mask_replayed=op["replayed"], mask_seeks=op["mask_seeks"])
            elif kind == "posting pages":
                totals.update(posting_page_requests=op["reads"], posting_leaves=op["leaves"])
            elif kind == "posting pairs":
                totals.update(counts_ms=op["counts_ms"], pairs_ms=op["pairs_ms"])
            elif kind == "covering index-only":
                totals.update(covering_keys=op["keys"], vm_hits=op["vm_hits"],
                              heap_fetches=op["heap_fetches"])
            elif kind == "excluded":
                totals.update(excluded_projections=op["projections"])
                # Older extension receipts expose the predicate count only.
                if "decoded" in op:
                    totals.update(decoded_paths=op["decoded"], decoded_vertices=op["vertices"])
    return {key: round(value, 3) for key, value in totals.items()}


def analyze(stdout, stderr, managed=False):
    active, probes, issues = {}, [], []
    for line in stderr.splitlines():
        if not line.startswith(("[TIME] begin ", "[TIME] probe=", "[TIME] failed ", "[PG] backend=")):
            continue
        words = line.split()
        if words[0] == "[PG]":
            pid = fields(words[1:2])["backend"]
            if pid not in active:
                issues.append(f"PG work outside timed contract on backend {pid}")
            else:
                active[pid]["operations"].append(operator(words[2:]))
            continue
        begin = words[1] == "begin"
        failed = words[1] == "failed"
        record = fields(words[2:] if begin or failed else words[1:])
        if "backend" not in record:
            raise ValueError("Engine lacks backend timing tags. Use --engine with a profiling-capable build.")
        pid = record["backend"]
        if begin:
            if pid in active:
                raise ValueError(f"Overlapping contracts on backend {pid}")
            active[pid] = dict(record, operations=[])
            continue
        probe = active.pop(pid, None)
        if not probe or probe["contract"] != record["contract"]:
            raise ValueError(f"Unmatched probe on backend {pid}")
        if failed:
            issues.append(f"Failed {record['phase']} for {record['contract']}")
        probe.update(record, failed=failed)
        if "elapsed" in probe:
            probe["elapsed_ms"] = float(probe.pop("elapsed").removesuffix("ms"))
        probes.append(probe)
    if active:
        issues.append("Unfinished timed contracts")
    if not probes:
        issues.append("No timed calls")
    work, decision = {}, {}
    for line in stdout.splitlines():
        if line.startswith('{"event":'):
            event = json.loads(line)
            if event["event"] == "work":
                work = event
            if event["event"] == "realize":
                decision = {key: event.get(key) for key in
                            ("disposition", "firmware_id", "program_id", "decision_id")}
    completed = [p for p in probes if not p["failed"]]
    totals = summarize(completed)
    if managed:
        # WalkAsync prints a summary and does not request the native PG scan receipt.
        match = re.search(r"\[(\d+) tokens, (\d+) probes, (\d+) ms .*? (\w+):.*?; a read, nothing witnessed\]", stdout)
        if not match:
            issues.append("Missing managed read-only walk summary")
        else:
            work.update(tokens_out=int(match[1]), db_probes=int(match[2]),
                        managed_ms=int(match[3]), pg_scan_status="not_collected")
            decision["disposition"] = match[4]
        if not any(p["operations"] for p in completed):
            issues.append("No PG notices. Managed walk cannot verify scan coverage independently.")
    elif work.get("pg_scan_status") != "measured":
        issues.append("Missing measured PostgreSQL scan receipt")
    else:
        for key in ("pg_gin_scans", "pg_postings", "pg_heap_visited", "pg_exact_pages", "pg_lossy_pages"):
            if totals.get(key, 0) != work[key]:
                issues.append(f"{key} counted {totals.get(key, 0)}, receipt {work[key]}")
    contracts = {}
    for p in completed:
        contracts.setdefault(p["contract"], []).append(p)
        # Keep the work of a single costly call visible within a repeated contract.
        p["counters"] = summarize([p])
    summary = {name: summarize(items) for name, items in contracts.items()}
    return dict(decision=decision, receipt=work, timed=totals, contracts=summary,
                probes=probes, incomplete=issues)


def where(binary, env):
    result = subprocess.run([binary, "--where"], env=env, capture_output=True)
    if result.returncode:
        raise ValueError("Could not resolve Engine configuration with --where")
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--engine", type=Path, help="Packaged native executable")
    mode.add_argument("--managed-cli", type=Path, help="Managed CLI DLL for a read-only walk")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--events", type=Path,
                        help="Also retain the native JSONL receipt, including prompt and evidence, for this run")
    parser.add_argument("--watch-ids", help="Comma-separated native handles to follow in --events")
    parser.add_argument("--seed", type=int, help="Native turn seed (default 1)")
    parser.add_argument("prompt")
    args = parser.parse_args()
    if args.events and (args.managed_cli or args.events.resolve() == args.output.resolve()):
        parser.error("--events needs a separate file and a native turn")
    if args.watch_ids is not None and (not args.events or not re.fullmatch(
            r"[0-9a-fA-F]{32}(?:,[0-9a-fA-F]{32})*", args.watch_ids)):
        parser.error("--watch-ids needs --events and comma-separated 128-bit hex handles")
    env = os.environ.copy()
    installed = shutil.which("laplace")
    if args.managed_cli and not installed:
        parser.error("Managed mode needs laplace --where for the client configuration")
    target = None
    if installed:
        client = where(installed, env)
        if client.get("configuration"):
            env.setdefault("LAPLACE_CONFIG", client["configuration"])
        binary = Path(client["executable"])
        env["PATH"] = str(binary.parent) + os.pathsep + env["PATH"]
        if not args.engine and env.get("LAPLACE_CONFIG") == client.get("configuration"):
            target = client
    elif not args.engine:
        parser.error("Specify --engine or install the Laplace CLI")
    if args.engine:
        binary = args.engine.resolve(strict=True)
    if target is None:
        target = where(binary, env)
    env["PGOPTIONS"] = (env.get("PGOPTIONS", "") +
                        " -c default_transaction_read_only=on -c client_min_messages=debug1").strip()
    env["LAPLACE_TIMES"] = "1"
    if args.managed_cli:
        if args.seed is not None:
            parser.error("The managed walk does not support an explicit seed")
        if not args.prompt.strip() or args.prompt.startswith("-"):
            parser.error("Managed walk requires one nonempty prompt, without leading options")
        command = ["dotnet", args.managed_cli.resolve(strict=True), "walk", args.prompt]
    else:
        args.seed = args.seed if args.seed is not None else 1
        watch = ["--watch-ids", args.watch_ids] if args.watch_ids else []
        command = [binary, "turn", "--read", "--times", "--receipt-stdout",
                   "--seed", str(args.seed), *watch, "--", args.prompt]
    start = time.perf_counter()
    run = subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = round((time.perf_counter() - start) * 1000, 3)
    if args.events:
        args.events.write_text("".join(line + "\n" for line in run.stdout.splitlines()
                                       if line.startswith('{"event":')), encoding="utf-8")
    report = analyze(run.stdout, run.stderr, managed=bool(args.managed_cli))
    if args.watch_ids:
        expected = sorted(args.watch_ids.lower().split(","))
        watches = [json.loads(line) for line in run.stdout.splitlines() if line.startswith('{"event":"watch"')]
        if not watches or any(sorted(e["id"] for e in event["entries"]) != expected for event in watches):
            report["incomplete"].append("Missing or incomplete watch receipt")
    report["target"] = {key: target[key] for key in ("database_host", "database")}
    if args.managed_cli:
        report["target"].update(managed_cli=str(command[1]), source="client configuration")
    else:
        report["target"].update(executable=target["executable"])
    report.update(process_ms=elapsed, seed=args.seed, exit_code=run.returncode)
    if run.returncode:
        report["incomplete"].append(f"Engine exited {run.returncode}")
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(report["target"]["database_host"], report["target"]["database"],
          report["decision"].get("disposition"), elapsed, "ms including startup")
    print("   ms   calls   empty   empty ms      rows   nominations   heap visits   full decodes   bitmap keys   contract")
    for name, row in sorted(report["contracts"].items(), key=lambda item: -item[1]["elapsed_ms"]):
        print(f"{row['elapsed_ms']:7.2f} {row['calls']:5d} {row['empty']:7d}"
              f" {row.get('empty_ms', 0):10.2f} {row['rows']:9d}"
              f" {row.get('pg_postings', 0):13d} {row.get('pg_heap_visited', 0):13d}"
              f" {row.get('decoded_paths', '-'):>14} {row.get('bitmap_keys', 0):13d}   {name}")
    for issue in report["incomplete"]:
        print(issue, file=sys.stderr)
    return 1 if report["incomplete"] else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(str(exc))
