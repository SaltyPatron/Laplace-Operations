"""Correlate the running production API's PostgreSQL sockets with server sessions."""
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import urllib.request


def connection(raw):
    fields = {}
    for item in raw.split(";"):
        if not item.strip():
            continue
        name, sep, value = item.partition("=")
        key = name.strip().casefold()
        if not sep or key in fields:
            raise ValueError("Malformed or duplicate database setting")
        fields[key] = value.strip()
    return fields["host"], int(fields.get("port", 5432)), fields["database"]


def placement(path, address):
    selected = {}
    for line in path.read_text().splitlines():
        name, _, raw = line.partition("=")
        if name in ("LAPLACE_DB", "LAPLACE_APP_DB"):
            if name in selected:
                raise ValueError("Duplicate database declaration")
            selected[name] = connection(shlex.split(raw)[0] if raw.startswith(("'", '"')) else raw)
    app, substrate = selected["LAPLACE_APP_DB"], selected["LAPLACE_DB"]
    if app[0] not in ("localhost", "127.0.0.1", "::1") or app[2] != "laplace-app":
        raise ValueError("Expected a local laplace-app database")
    addresses = {row[4][0] for row in socket.getaddrinfo(substrate[0], substrate[1], type=socket.SOCK_STREAM)}
    if addresses != {address} or substrate[2] != "laplace":
        raise ValueError("API does not select laplace on the declared fallback")
    return app, substrate


def endpoint(raw):
    host, port = raw.rsplit(":", 1)
    ip = ipaddress.ip_address(host.strip("[]"))
    return str(getattr(ip, "ipv4_mapped", None) or ip), int(port)


def peers(lines, pid, target):
    found = []
    for row in lines.splitlines():
        parts = row.split()
        if len(parts) < 6 or parts[0] != "ESTAB" or f"pid={pid}," not in row:
            continue
        if endpoint(parts[4]) == target:
            found.append(endpoint(parts[3]))
    if not found:
        raise ValueError("No established connection from the running API to the expected PostgreSQL server")
    return found


def run(*args):
    return subprocess.check_output(args, text=True, timeout=12).strip()


def api(p):
    if socket.gethostname().split(".")[0] != p["production"]:
        raise ValueError("Unexpected API host")
    prefix = Path(p["prefix"])
    app, substrate = placement(prefix / "app/laplace-api.env", p["address"])
    pid = int(run("systemctl", "show", "-p", "MainPID", "--value", "laplace-api.service"))
    if not pid or Path(f"/proc/{pid}").stat().st_uid != os.geteuid():
        raise ValueError("API process does not match the declared service identity")
    with urllib.request.urlopen(p["base"].rstrip("/") + "/health/ready", timeout=12) as response:
        ready = json.loads(response.read(1024 * 1024))
        edge = bool(response.headers.get("cf-ray"))
    if any(ready.get(k) is not True for k in ("ready", "substrate_reachable", "perfcache_ready")):
        raise ValueError("Production API did not report a populated and ready substrate")
    connections = peers(run("ss", "-Hntp"), pid, (p["address"], substrate[1]))
    return dict(pid=pid, application=app, substrate=substrate, client_sockets=connections,
                cloudflare_ray_observed=edge, release=(prefix / "app/.laplace-source-revision").read_text().strip())


def database(p):
    if socket.gethostname().split(".")[0] != p["fallback"]:
        raise ValueError("Unexpected database host")
    sql = """SELECT json_build_object('database',current_database(),'tier0',laplace_fingerprint(),
        'version',current_setting('server_version_num'),'port',current_setting('port'),
        'clients',(SELECT json_agg(json_build_array(host(client_addr),client_port))
          FROM pg_stat_activity WHERE datname=current_database() AND client_addr IS NOT NULL))"""
    proof = json.loads(run(*p["psql"], "-XwAtq", "-d", "laplace", "-c", sql))
    clients = proof.pop("clients") or []
    if (proof["database"] != "laplace" or int(proof["version"]) // 10000 != 18
            or not re.fullmatch("[0-9a-f]{64}", proof["tier0"]) or proof["tier0"] == "0" * 64
            or int(proof["port"]) != p["port"]):
        raise ValueError("Fallback PostgreSQL identity failed")
    if not any(peer in clients for peer in p["sockets"]):
        raise ValueError("No matching production API session in the fallback laplace database")
    return dict(proof, host=p["fallback"], matched_session=True)


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    print(json.dumps({"api": api, "database": database}[payload["phase"]](payload)))
