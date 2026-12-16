"""Restore a Riemann collection from the native reader into a new tree, then compare disk bytes."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

from riemann_roots import manifest


def extended(path):
    absolute = str(path.absolute())
    return Path("\\\\?\\" + absolute) if os.name == "nt" and not absolute.startswith("\\\\?\\") else path


def output_path(dest, path):
    target = extended(dest / path)
    if target.is_symlink() or not target.resolve().is_relative_to(extended(dest).resolve()):
        raise ValueError(f"Redirected output for {path}")
    return target


def merge_journals(journal, results, resume):
    # The worker ledgers were rechecked against the source and restored files.
    # An interrupted merge may have left a prefix of complete rows.
    if journal.is_symlink():
        raise ValueError("Refusing redirected journal")
    mode = "r+b" if resume and journal.exists() else "xb+"
    with journal.open(mode) as ledger:
        at_end = mode == "xb+"
        for part, _, _ in results:
            with part.open("rb") as rows:
                for row in rows:
                    if not at_end:
                        prior = ledger.readline()
                        if prior == row:
                            continue
                        if prior:
                            raise ValueError("Merged journal disagrees with worker journals")
                        at_end = True
                    ledger.write(row)
        if not at_end and ledger.read(1):
            raise ValueError("Unexpected rows past export range")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("openai-erh-2026", "alpoge-rh-2026"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--database", default="laplace")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--roots", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--engine", default="laplace")
    parser.add_argument("--config")
    parser.add_argument("--window", type=int, default=256)
    parser.add_argument("--jobs", type=int, default=1, help="Concurrent native readers over disjoint ordinal ranges")
    parser.add_argument("--first", type=int, default=1, help="First ordinal in this export")
    parser.add_argument("--last", type=int, help="Last ordinal in this export")
    parser.add_argument("--resume", action="store_true", help="Validate and resume a matching unfinished export")
    parser.add_argument("--legacy-without-pdf", action="store_true", help="Use the earlier source inventory that omitted PDF inputs")
    args = parser.parse_args()
    if args.jobs <= 0 or args.window <= 0:
        parser.error("require positive jobs and window sizes")
    original, expected = manifest(args.root, args.source, include_pdf=not args.legacy_without_pdf)
    order = list(expected)
    stop = args.last if args.last is not None else len(order)
    if args.first < 1 or stop < args.first or stop > len(order):
        parser.error("invalid ordinal range")
    roots = json.loads(args.roots.read_bytes())
    if roots["source"] != args.source or [entry[:2] for entry in roots["files"]] != [[p, expected[p]] for p in order]:
        raise ValueError("Recomputed file list does not match manifest")
    if args.destination.is_symlink() or getattr(args.destination, "is_junction", lambda: False)():
        raise ValueError("Refusing redirecting destination")
    dest = args.destination.resolve()
    if dest.is_relative_to(args.root.resolve()) or args.root.resolve().is_relative_to(dest):
        raise ValueError("Destination and reference directories must be disjoint")
    partial = args.first != 1 or stop != len(order)
    dest.mkdir(parents=True, exist_ok=args.resume or partial)
    # Only transport is parallel. The native reader independently addresses
    # each file through the same witness. Every result keeps its full ordinal.
    width = stop - args.first + 1
    jobs = min(args.jobs, width)
    boundaries = [args.first + width * i // jobs for i in range(jobs + 1)]

    def restore(index):
        first, stop = boundaries[index], boundaries[index + 1] - 1
        suffix = f".{first}-{stop}" if partial or jobs > 1 else ""
        journal = dest.parent / (dest.name + suffix + ".files.jsonl")
        total = 0
        count = first - 1
        packaged = 0
        if journal.is_symlink():
            raise ValueError("Refusing redirected journal")
        if args.resume and journal.exists():
            with journal.open(encoding="utf-8") as previous:
                for line in previous:
                    rec = json.loads(line)
                    if count >= stop:
                        raise ValueError("Export journal exceeds selected range")
                    path = order[count]
                    if rec["root"] != args.source_id or rec["path"] != path or rec["ordinal"] != count + 1:
                        raise ValueError("Wrong export journal")
                    disk = output_path(dest, path).read_bytes()
                    if (rec["content"] != roots["files"][count][2] or rec["bytes"] != len(disk)
                            or rec["sha256"] != expected[path] or sha256(disk).hexdigest() != expected[path]
                            or disk != extended(original / path).read_bytes()):
                        raise ValueError(f"Recheck failed for {path}")
                    count += 1
                    total += rec["bytes"]
                    packaged += rec["packaged"]
        command = [args.engine] + (["--config", args.config] if args.config else [])
        command.extend(["render-source", "-d", f"host={args.host} dbname={args.database}",
                        "--window", str(args.window), "--first", str(count+1), "--last", str(stop), args.source_id])
        # No original file path, manifest, expected text or hash goes to the renderer.
        if count < stop:
            with journal.open("a" if args.resume else "x", encoding="utf-8", newline="\n") as ledger:
                proc = subprocess.Popen(command, stdout=subprocess.PIPE)
                try:
                    for line in proc.stdout:
                        row = json.loads(line)
                        path = "/".join(row["path"])
                        if (count >= stop or row["ordinal"] != count+1 or path != order[count] or not row["path"] or
                                PurePosixPath(path).is_absolute() or
                                any(p in ("", ".", "..") or set(p) & set("/\\:\0") for p in row["path"])):
                            raise ValueError(f"Unexpected path at {count+1}: {path}")
                        if row["content"] != roots["files"][count][2]:
                            raise ValueError(f"Unexpected content identity for {path}")
                        retain = path.endswith((".lean", ".tex")) or (
                            not args.legacy_without_pdf and path.endswith(("lake-manifest.json", "lakefile.toml", ".md", ".pdf")))
                        if row["packaged"] != retain:
                            raise ValueError(f"Unexpected retention mode for {path}")
                        target = output_path(dest, path)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        data = bytes.fromhex(row.pop("hex")) if path.endswith(".pdf") else row.pop("text").encode("utf-8")
                        if args.resume and target.exists():
                            # A worker can stop between the exclusive write and the journal flush.
                            if target.read_bytes() != data:
                                raise ValueError(f"Unjournaled file disagrees with native renderer for {path}")
                        else:
                            with target.open("xb") as stream:
                                stream.write(data)
                        # Compare the closed file on disk, not the buffer just sent to it.
                        disk = target.read_bytes()
                        digest = sha256(disk).hexdigest()
                        if digest != expected[path] or disk != extended(original / path).read_bytes():
                            raise ValueError(f"Byte mismatch for {path}: {digest} vs {expected[path]}")
                        row.update(path=path, root=args.source_id, bytes=len(disk), sha256=digest)
                        ledger.write(json.dumps(row, ensure_ascii=False) + "\n")
                        total += len(disk)
                        packaged += int(retain)
                        count += 1
                        if count % 1000 == 0:
                            ledger.flush()
                            print(f"{count}/{stop} restored and compared, {total} bytes", file=sys.stderr, flush=True)
                    if proc.wait():
                        raise RuntimeError(f"Native renderer exited with {proc.returncode}")
                finally:
                    proc.stdout.close()
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait()
        if count != stop:
            raise ValueError(f"Expected final ordinal {stop}, got {count}")
        return journal, packaged, total

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(restore, range(jobs)))
    journal = results[0][0]
    if jobs > 1:
        suffix = f".{args.first}-{stop}" if partial else ""
        journal = dest.parent / (dest.name + suffix + ".files.jsonl")
        merge_journals(journal, results, args.resume)
    packaged = sum(item[1] for item in results)
    total = sum(item[2] for item in results)
    print(json.dumps(dict(host=args.host, database=args.database, source=args.source, witness=args.source_id,
                          directory=str(dest), ledger=str(journal), files=width, jobs=jobs,
                          first=args.first, last=stop, syntax_files=packaged,
                          bytes=total, mismatches=0), indent=2))


if __name__ == "__main__":
    main()
