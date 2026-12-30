"""Replay ICX compile options from Ninja without writing to the active build.
Run inside an x64 MSVC development shell, with Ninja on PATH, e.g.
python icx-work.py D:/Libraries/build/Laplace results
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("build",type=Path)
ap.add_argument("out",type=Path)
ap.add_argument("--only",nargs="+")
args = ap.parse_args()
out = args.out.resolve()
out.mkdir(exist_ok=True, parents=True)
units = {"Laplace-Native": ["highway", "tier0_map", "map"],
         "Laplace-Engine": ["program_relation_words", "program_dag_context", "program_resolve",
                            "program_endpoints", "program_spans", "db_metadata", "pg_contract", "read_cache"],
         "Laplace-postgres": ["frontier_gin_counts", "frontier_gin_claims", "frontier_index",
                              "frontier_gin", "frontier_gin_pages", "enrichment_merge", "gist4d_knn"]}
if os.name != "nt":
    raise SystemExit("Use the Windows ICX CL-mode build with MSVC headers")
for component, files in units.items():
    build = (args.build / component / "icx-release").resolve()
    entries = json.loads(subprocess.check_output(["ninja", "-C", str(build), "-t", "compdb"]))
    for base in files:
        if args.only and base not in args.only:
            continue
        record = next(r for r in entries if Path(r["file"]).name == base + ".c")
        source = Path(record["file"]).resolve(strict=True)
        original = record["command"]
        compiler = Path(original.split('"')[1]).resolve(strict=True)
        if compiler.name.lower() != "icx.exe" or not source.is_file():
            raise ValueError(compiler)
        # Keep all original mode, include, preprocessor and optimization flags.
        prefix = re.split(r" -QMD | /Fo", original, maxsplit=1)[0]
        if prefix == original or re.search(r'[/\-](?:Fd|Fo|QMF|QMT)|[&|><]',prefix):
            raise ValueError("Unknown output flags or shell syntax")
        listing = out / (base + ".asm")
        report = out / (base + ".optrpt")
        extras = ["/Qopt-report:max", "/Qopt-report-phase:loop,vec", "/Qopt-report-file:"+str(report),
                  "/Fo"+str(out/(base+".obj")),
                  "/Fd"+str(out/(base+".pdb")), "-c", str(source)]
        cmd = prefix + " " + subprocess.list2cmdline(extras)
        log = out / (base+".log")
        (out/(base+".command.txt")).write_text(cmd,encoding="utf-8")
        with log.open("w",encoding="utf-8") as fp:
            run = subprocess.run(cmd, executable=str(compiler), cwd=out, stdout=fp, stderr=subprocess.STDOUT)
        if not run.returncode:
            with listing.open("wb") as asm:
                subprocess.run(["dumpbin.exe", "/nologo", "/disasm", str(out/(base+".obj"))],stdout=asm,check=True)
        if run.returncode or not report.exists() or not listing.exists():
            raise RuntimeError((base,run.returncode,log.read_text(errors="replace")[:900],list(out.glob(base+".*"))))
        print(component,base,report.stat().st_size,listing.stat().st_size,flush=True)
