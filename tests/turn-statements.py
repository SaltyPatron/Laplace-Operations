"""Live, read-only counter checks on the installed desktop PostgreSQL and chess ROM."""
from pathlib import Path
import runpy
from types import SimpleNamespace


def main():
    audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "audit" / "turn-statements.py"))
    args = SimpleNamespace(host=None, reader=None, candidate=None, release_root=None)
    _, _, _, env, _, query, _ = audit["verified_target"](args)
    env["PGOPTIONS"] += " -c track_functions=all"
    state = audit["gin_state"](query)
    indexes = state["indexes"]
    policy = (Path(__file__).resolve().parents[1] / "installation" / "gin-pending-list-limit").read_text().strip()
    if not policy.endswith("MB") or state["reader_limit_bytes"] != int(policy[:-2]) * 1024**2:
        raise RuntimeError(f"The reader GIN limit differs from {policy}")
    overrides = [name for name, item in indexes.items() if item["override_bytes"] is not None]
    if overrides:
        raise RuntimeError(f"Unexpected GIN pending limit overrides on {overrides}")
    if any(i["pending_pages"] < 0 for i in indexes.values()):
        raise RuntimeError("Negative GIN pending-page count")
    snapshot = audit["snapshot_sql"](query)
    before = query(snapshot)
    if before["track"] != "all":
        raise RuntimeError("The nested SQL check requires pg_stat_statements.track=all")
    # PostGIS obtains version information through several nested SQL statements.
    version = query("SELECT to_json(postgis_full_version())")
    middle = query(snapshot)
    calls = audit["changes"](before, middle)
    if not version or {row["toplevel"] for row in calls} != {False, True}:
        raise RuntimeError("Expected both the outer version query and nested SQL")

    # Laplace-postgres/tests/sql/chess.sql specifies the ROM slot and path for e4.
    # The SQL wrapper and the C function can share a single statement counter.
    square = query("""
        SELECT json_agg(json_build_array(section,slot,tier)) FROM laplace_chess_records(
          ARRAY[laplace_compose(ARRAY[laplace_cp_id(ascii('e')),laplace_cp_id(ascii('4'))])])
    """)
    after = query(snapshot)
    routines = audit["function_changes"](middle, after)
    signatures = {r["signature"] for r in routines if r["calls"] > 0}
    expected = {"laplace_chess_records(blake3[])", "laplace_chess_records_ewkb(blake3[])"}
    if square != [["square", 28, 1]] or not expected <= signatures:
        raise RuntimeError(f"Unexpected ROM result {square} or missing calls {expected - signatures}")
    print("Recorded nested SQL and both the chess wrapper and native C function on the installed database")


if __name__ == "__main__":
    main()
