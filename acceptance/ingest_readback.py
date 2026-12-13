"""Read the same operator records as the browser, without exposing process arguments or logs."""
from collections import Counter
import json
import socket
import sys
import urllib.request


def check(p):
    if socket.gethostname().split(".")[0].lower() != p["host"].lower():
        raise ValueError("Unexpected application host")
    helper = {"__name__": "platform_access"}
    exec(compile(p["audit"], "platform-access-audit.py", "exec"), helper)
    base = helper["origin"](p["origin"])
    token = p.get("token") or helper["credential"]()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), helper["NoRedirect"]())
    checks, ingress = {}, {}
    for route, key in (("ingest/runs?limit=25", "rows"), ("ingest/processes", "data")):
        status, result = helper["read_admin"](opener, base, route, token)
        ingress[route] = status
        if status != 200 and p["host"] in ("hart-server", "hart-prod"):
            status, result = helper["read_admin"](opener, "http://127.0.0.1:5187", route, token)
        if status != 200 or not isinstance(result.get(key), list):
            raise ValueError(f"{route} did not return the operator contract (HTTP {status})")
        checks[key] = result[key]
    rows = checks["rows"]
    active = {r.get("process_run_id") for r in checks["data"] if r.get("process_run_id")}
    fields = ("run_id", "status", "phase", "started_at", "ended_at", "files_done", "files_total",
              "input_units_done", "input_units_total", "entities", "physicalities", "attestations")
    return dict(host=p["host"], origin=base, ingress_status=ingress, api_processes=len(checks["data"]),
                matched_processes=sum(r.get("run_id") in active for r in rows),
                recent_statuses=dict(Counter(row["status"] for row in rows)),
                latest=[{k: row.get(k) for k in fields} for row in rows[:2]])


if __name__ == "__main__":
    print(json.dumps(check(json.load(sys.stdin))))
