"""Compare named checkout files with the registered Laplace Workspace in one read-only snapshot.

Supply workspace-relative paths and LAPLACE_CONNINFO as for workspace_integrity.py.
Exit zero only for byte-identical source projections. No source text is printed.
"""
import argparse
import json
from pathlib import Path

from workspace_integrity import Snapshot, array, compare, files_at, inventory, workspace_witnesses


def inspect(db, requested, sources):
    witnesses = workspace_witnesses(db)
    if len(witnesses) != 1:
        raise ValueError(f"expected one workspace witness, found {len(witnesses)}")
    trunk, = witnesses
    files = files_at(db, trunk)
    if not files:
        raise ValueError("no workspace file paths found")
    intact = {row[1]: row[4] for row in files}
    if len(intact) != len(files):
        raise ValueError("repeated workspace file handles")
    # Resolve paths in bulk before asking the source reader for any file bodies.
    paths = {}
    for key, name in db.rows(f"""
        SELECT json_build_array(entity, pathname)
        FROM laplace_file_metadata({array(intact)}) WHERE is_file"""):
        if not name or key not in intact:
            raise ValueError("invalid workspace file metadata")
        path = name.lstrip("/").replace("\\", "/")
        if path in paths:
            raise ValueError(f"ambiguous workspace path: {path}")
        paths[path] = key
    if len(paths) != len(files) or set(paths.values()) != set(intact):
        raise ValueError("incomplete workspace file metadata, cannot establish path coverage")
    keys = [paths[p] for p in requested if p in paths and p in sources]
    rows = compare(db, keys, sources) if keys else {}
    for path in requested:
        key = paths.get(path)
        result = dict(trunk=trunk, path=path, file=key)
        if path not in sources:
            result["state"] = "outside_checkout_inventory"
        elif key is None:
            result["state"] = "checkout_only"
        elif not intact[key]:
            result["state"] = "root_mismatch"
        elif key not in rows:
            result["state"] = "no_rendered_text"
        elif rows[key]["path"] != path:
            result["state"] = "path_mismatch"
        else:
            result.update(rows[key])
        yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    requested = dict.fromkeys(p.replace("\\", "/") for p in args.paths)
    sources = inventory(args.root.resolve(), requested)
    passed = True
    with Snapshot() as db:
        for result in inspect(db, requested, sources):
            print(json.dumps(result))
            if result["state"] != "exact":
                passed = False
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
