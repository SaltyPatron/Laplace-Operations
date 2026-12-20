"""Inventory limit sites and reconcile installed ops.api() with Laplace MCP.

Run from the workspace with python Laplace-Operations/audit/result-limits.py
--output <outside-directory>. For catalog linkage, put the CSV returned by
api-implementation.sql, the CSV from SELECT * FROM ops.api() and the raw
stdio MCP reply to unfiltered 'api' in that directory as api-implementation.csv,
ops-api.csv and mcp-api.jsonl respectively. Use --catalog --check to verify them.
No reported site is automatically a defect. Review input qualification,
candidate ordering, resource exhaustion and the semantics of the caller.
Macros, computed values, generated code and indirect calls need manual checks.
"""
import argparse
import csv
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPOS = ("Laplace-postgres", "Laplace-Native", "Laplace-Engine", "Laplace-MCP",
         "Laplace", "Laplace-UCI", "Laplace-Operations")
SKIP = re.compile(r"(^|/)(?:\.git[^/]*|tests?|fixtures?|examples?|benchmarks?|dist|build|target|vendor|external|third[_-]?party|node_modules|obj|bin|secrets?|archive|audit|agents|generated)(/|$)|\.Tests/", re.I)
FILES = re.compile(r"\.(?:[ch]|[ch]pp|cc|cs|def|sql(?:\.in)?|ts[x]?|[cm]?js|firmware|py|ps1|psm1|sh|bash)$", re.I)
BOUND = r"(?:fan(?:out)?|walkfan|k|top[_-]?k|hops?|breadth|depth|nodes|limit|lim|off(?:set)?|cap(?:acity)?|keep|rounds?|max(?:imum)?|min(?:imum)?|budget|beam|threshold|rows|take|sample|width|radius|nearest)"
CONTROL = re.compile(r"\b\w*?(?:(?:max|min|top)_\w+|(?:\w+_)?"+BOUND+r")\b", re.I)
RULES = {
    "sql-literal": r"\b(?:limit|fetch\s+(?:first|next))\s+[\d]+",
    "sql-expression": r"\b(?:limit|fetch\s+(?:first|next))\s+(?!\d)[($:@a-z_]",
    "clamp-or-slice": r"\.(?:Take|Clamp|slice|substring|trunc(?:ate)?)\s*\(|\b(?:least|greatest|fmin|fmax|min|max)\s*\([^;\n]*?\d+",
    "branch": r"(?:[<>]=?|==|!=)\s*[-+]?(?:\d+(?:[.]\d*)?|[.]\d+)\b.*(?:break|return|continue)|\b(?:df|hub|fan|fanout|depth|hops?|n\w+|lim\w*|keep|count|rank|len\w*|size|score|confidence|matches)\s*[<>]=?\s*[\d.]",
    # Also capture consumers of named capacities and stage-level probe
    # reservations. Neither the declaration nor a schedule width alone can
    # establish whether the consumer loses evidence.
    "named-bound": r"(?-i:(?:<=?|>=?|==|!=)\s*(?:\([^)]*\)\s*)?[A-Z][A-Z0-9_]*_[A-Z0-9_]+\b)",
    "preset-gate": r"\b(?:preset\s*(?:<=?|>=?|==|!=)\s*LP_ENVELOPE_[A-Z_]+|db_probes\s*\+\s*\d+\s*[<>=])",
    "probe-reservation": r"\b(?:can_spend_probes|require_probes)\s*\((?!\s*State\s*\*)[^,]+,(?!\s*(?:1|need)\s*\))\s*[^)]*\)",
    "fixed-storage": r"\b\w+\s*\[\s*(?:[1-9]\d+|[A-Z_]{3,})\s*\]\s*(?:[,;=]|\[)",
    "budget": r"\b(?:\w+_)?(?:budget|cutoff|threshold|beam|top_?k|walkfan|fanout|fan|hops?|max_\w+|min_\w+|limit|cap|depth|keep|breadth)\b",
    "time": r"\b(?:timeout\w*|deadline\w*|elapsed\w*|statement_timeout|time_limit|movetime\w*)\b",
    "truncation": r"\b(?:truncat\w*|partial|cut|overflow|saturat\w*|hub)\b",
}
RULES = {k: re.compile(v, re.I) for k, v in RULES.items()}
REGRESSIONS = {
    "Laplace-MCP/native/api_code_graph.c": r"ndef\s*<\s*16\b|calls\.n\s*<\s*256\b|file\[4\]|long l\[16\]",
    "Laplace-postgres/src/chess_roster.c": r"cap\s*>\s*512\b|collected\s*>=\s*c->cap|cand_fnodes->n\s*>=\s*256\b",
    "Laplace-MCP/native/api_chess_games.c": r"WALK_DEPTH|PLIES_MAX|PAGE_MAX",
    "Laplace-Engine/src/db/read.c": r"arg_i32\(&args,\s*128\)",
    "Laplace-postgres/src/explore_graph.c": r"claim_cap|holder_fan|claim_fan|lane_cap|depth\s*<\s*64|lp_pg_preview_holders",
    "Laplace-postgres/src/read_ops_response.c": r"df\s*>\s*(8192|32)\b|max_rounds\s*>\s*8",
    "Laplace-postgres/src/couple.c": r"Int64GetDatum\(\s*fan\s*\+\s*1\s*\)|sc\.held\[|\+\+c->held\[",
    "Laplace-postgres/src/frontier_gin_salience.c": r"part_high_df|part_est_df|pred_pages|\bexp_co\b|tot_cp\s*<=\s*256",
    "Laplace-postgres/src/frontier_gin_claims.c": r"pred_pages\s*\*\s*\(int64\)\(nfirst",
    "Laplace-postgres/src/frontier_gin_counts.c": r"predictNumber|count\s*\+=\s*32\b|\bexp_co\b",
    "Laplace-Engine/src/forward/program_couple.c": r"\belect_horizon\b|role_w\s*>=\s*mean_fw_role|\bkeep\s*\+\s*1\s*:\s*keep\b",
    "Laplace-Engine/src/forward/program.c": r"\b(?:elect_horizon|any_high_info|bmul|global_hub_h|hub_fan)\b|lnp\s*<=\s*8\b|reader_text\(st->rd,\s*&realize_id,\s*[1-9]|work\.db_probes\s*\+\s*3\s*<|preset\s*>\s*LP_ENVELOPE_FAST|can_spend_probes\(st,\s*(?:fw\.steps\s*\+|[234]\b)|tied\s*\[\s*192\s*\]|nt\s*<\s*192\b|st->df\[i\]\s*>\s*fw\.fan|1000\s*\+\s*i\)",
    "Laplace-Engine/src/forward/program_internal.h": r"\blp_fan_info_horizon\b|\bLP_SPEC_MAX_NODES\b|\bCELL_HEADS\b|\blong\s+df(?:_exact)?\[|spans\[MAXOCC\]",
    "Laplace-Engine/src/forward/program_steer.c": r"\bELECT_HORIZON\b|ELECT->fan|reader_parts\([^;]*,\s*(?:16|64)\s*\)|prompt_len\s*>=\s*1024|pcp\[512\]|vl\s*>\s*64\b",
    "Laplace-Engine/src/forward/program_layer.c": r"\bLP_SPEC_MAX_NODES\b|\bWraw\b|ctx_hub\[[^]]+\]\s*\?\s*st->fw->fan\s*\+\s*1",
    "Laplace-Engine/src/forward/program_activity.c": r"activity_depth|->fw->fan|fw->hops\s*<",
    "Laplace-Engine/src/forward/program_walk.c": r"\bctx_hub\b",
    "Laplace-Engine/src/forward/program_orient.c": r"rounds\+\+\s*<\s*fw->hops",
    "Laplace-Engine/src/forward/program_resolve.c": r"content_fan|st->df\[i\]\s*>\s*st->fw->fan|claims_each\([^;]*CLAIM_FIRST,\s*fw->fan|(?:row->df|frequencies\[alt\])\s*>\s*LONG_MAX|k\s*<\s*MAXOCC\s*&&\s*!lp_id_eq\(&span",
    "Laplace-Engine/src/forward/program_session.c": r"nwatch\s*>\s*MAXOCC|cli_env\.max_wall_us\s*=\s*\d+",
    "Laplace-Engine/src/forward/engine_abi.c": r"\benv\.max_wall_us\s*=\s*\d+",
    "Laplace-Engine/src/forward/pull.c": r"position\s*:\s*1\s*<<\s*30|parts\[64\]|any\s*<\s*8\b|nto\s*=\s*argc[^;]+\?[^;]+:\s*64\b|s->n\s*<\s*16\b",
    "Laplace-Engine/src/db/sql_catalog.def": r"FORWARD_MCP",
    "Laplace/app/Laplace.Endpoints.OpenAICompat/SubstrateClient.Explore.cs": r"ComputeDefaultWalkCapacity|\b16384\b",
    "Laplace/app/Laplace.Mcp/SubstrateTools.Graph.cs": r"JsonRows\([^)]*int (limit|cap)|\.Take\(128\)",
}
SPI = re.compile(r"\b(SPI_(?:exec(?:ute)?(?:p|_plan|_snapshot|_with_args|_plan_with_paramlist|_extended|_plan_extended)?|cursor_(?:fetch|move)))\s*\(")
C_TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)


def spi_calls(code):
    # Ignore commas and parentheses inside strings, nested calls and C comments.
    masked = C_TOKEN.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), code)
    # The final argument to SPI_execute_plan_extended is an options
    # pointer. Check the actual tuple limit too, including later writes.
    # Indirect aliases and computed values still need manual review.
    for found in re.finditer(r'(?:\.|->)\s*tcount\s*=(?!=)\s*([^,;}]+)', masked):
        count = " ".join(found[1].split())
        yield code.count("\n", 0, found.start()) + 1, "spi-tcount", "options.tcount "+count
    for found in SPI.finditer(masked):
        depth, start = 1, found.end()
        for i in range(start, len(masked)):
            ch = masked[i]
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "," and depth == 1:
                start = i + 1
            if not depth:
                break
        count = masked[start:i].strip()
        kind = "options" if "extended" in found[1] else ("cursor" if "cursor" in found[1] else "tcount")
        yield code.count("\n", 0, found.start()) + 1, "spi-"+kind, found[1]+" "+count


def catalog(out, symbols, bindings):
    with (out/"api-implementation.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    # A broken catalog join can hide overloads even when both sides of the
    # MCP comparison agree. Compare all four raw fields as a multiset.
    with (out/"ops-api.csv").open(encoding="utf-8-sig", newline="") as f:
        raw = list(csv.DictReader(f))
    def identities(records):
        return Counter((r["name"], r["args"], r["returns"], r["kind"]) for r in records)
    if not raw or identities(raw) != identities(rows):
        raise ValueError("implementation mapping differs from SELECT * FROM ops.api()")
    operations = None
    for line in (out/"mcp-api.jsonl").read_text(encoding="utf-8-sig").splitlines():
        for item in json.loads(line).get("result", {}).get("content", []):
            data = json.loads(item["text"])
            if "operations" in data:
                operations = data["operations"]
                if data["count"] != len(operations):
                    raise ValueError("incomplete MCP response")
                break
        if operations is not None:
            break
    if operations is None:
        raise ValueError("missing api response")
    tools = {(op["name"], op["parameters"], op["returns"]): op for op in operations}
    if len(tools) != len(operations):
        raise ValueError("duplicate MCP signature")
    discrepancies = []
    with (out/"api-limits.tsv").open("w", newline="", encoding="utf8") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["signature", "policy", "MCP", "bound parameters", "SQL clauses",
                    "implementation", "source by symbol/name", "declaration candidates", "documented", "parameters"])
        for r in rows:
            key = (r["name"], r["args"], r["returns"])
            op = tools.pop(key, None)
            if (op is not None) != (r["read_policy"] == "eligible"):
                discrepancies.append(r["signature"])
            inputs = r["args"].split("OUT ", 1)[0].rstrip(", ")
            bounds = [a for a in inputs.split(", ") if CONTROL.search(a.split(" ", 1)[0])]
            w.writerow([r["signature"], r["read_policy"], bool(op), " | ".join(bounds),
                        r["sql_bounds"], r["symbol"] or r["lanname"],
                        " ".join(symbols.get(r["symbol"], [])),
                        " ".join(bindings.get(r["name"], [])), bool(r["documentation"]), r["args"]])
    print("Catalog:", len(rows), "MCP:", len(operations), Counter(r["read_policy"] for r in rows))
    if discrepancies or tools:
        raise ValueError(("catalog mismatches", discrepancies, list(tools)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    out = args.output.resolve()
    if out.is_relative_to(ROOT):
        parser.error("write reports outside the repositories")
    out.mkdir(parents=True, exist_ok=True)
    symbols, bindings = defaultdict(list), defaultdict(list)
    sites, checked, errors = Counter(), set(), []
    with (out/"result-limits.tsv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["path", "line", "review", "matched expression"])
        for repo in REPOS:
            directory = ROOT/repo
            files = subprocess.check_output(["git", "-C", str(directory), "ls-files", "-z"]).decode().split("\0")
            for name in files:
                if SKIP.search(name) or not FILES.search(name):
                    continue
                path = repo+"/"+name
                code = (directory/name).read_text(encoding="utf-8-sig", errors="replace")
                if path in REGRESSIONS:
                    checked.add(path)
                    if re.search(REGRESSIONS[path], code):
                        errors.append(path)
                if "SPI_" in code and name.endswith((".c", ".h", ".cpp")):
                    for n, kind, expr in spi_calls(code):
                        writer.writerow([path, n, kind, expr])
                        sites[kind] += 1
                        # No direct SPI statement in this tree needs a prefix.
                        # A future nonzero count needs review with its caller.
                        if kind == "spi-tcount" and expr.split(maxsplit=1)[-1] != "0":
                            errors.append(f"{path}#{n} {expr}")
                for n, line in enumerate(code.splitlines(), 1):
                    if line.lstrip().startswith(("//", "/*", "* ", "--", "# ")):
                        continue
                    if "PG_FUNCTION_INFO_V1" in line:
                        for sym in re.findall(r"PG_FUNCTION_INFO_V1\((\w+)\)", line):
                            symbols[sym].append(f"{path}#{n}")
                    if ".sql" in name:
                        for binding in re.findall(r"\b(?:function|procedure)\s+(?:@extschema@\.|public\.)?((?:ops\.)?\w+)\s*\(", line, re.I):
                            if re.search(r"\bCREATE\b", line, re.I):
                                bindings[binding].append(f"{path}#{n}")
                    for kind, pattern in RULES.items():
                        if match := pattern.search(line):
                            writer.writerow([path, n, kind, match[0]])
                            sites[kind] += 1
    print("Review sites:", sites)
    if args.catalog:
        catalog(out, symbols, bindings)
    if args.check and (errors or set(REGRESSIONS)-checked):
        raise ValueError(("regressions or missing sources", errors, sorted(set(REGRESSIONS)-checked)))


if __name__ == "__main__":
    main()
