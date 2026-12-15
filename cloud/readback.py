"""Read installed Linux host facts without sourcing shell configuration or secrets."""
import json
import os
from pathlib import Path
import platform
import re
import shlex
import time
import shutil
import socket
import subprocess
import sys


def probe(*args, stdin=None):
    try:
        result = subprocess.run(args, input=stdin, text=True, capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def progress(work):
    # Include only operational counters, never content paths, inputs or error text.
    fields = ("ts", "pid", "event", "run_id", "source", "files_total", "files_done", "bytes_done",
              "bytes_total", "entities", "physicalities", "attestations", "elapsed_ms")
    directory = work / "logs/ingest/runs"
    runs = []
    for path in sorted(directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:6]:
        try:
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                stream.seek(max(info.st_size - 65536, 0))
                lines = stream.read().split(b"\n")[:-1]
                if not lines:
                    continue
                last = json.loads(lines[-1])
            row = {k: last[k] for k in fields if k in last}
            if not re.fullmatch("[a-zA-Z0-9._-]+", row.get("source", "")):
                row.pop("source", None)
            row["age_seconds"] = int(time.time() - info.st_mtime)
            row["process_present"] = bool(isinstance(row.get("pid"), int) and
                                           Path(f"/proc/{row['pid']}/comm").is_file() and
                                           Path(f"/proc/{row['pid']}/comm").read_text().strip() == "laplace")
            runs.append(row)
        except (ValueError, OSError) as error:
            runs.append({"unreadable": type(error).__name__})
    return runs


def inspect():
    host = socket.gethostname().split(".")[0]
    if len(sys.argv) != 2 or host != sys.argv[1]:
        raise ValueError("Unexpected Linux host")
    machine = Path("/etc/laplace/machine.env")
    config = {}
    names = "PGHOST PGPORT PG_DIR PG_PREFIX PGDATA PGSERVICE ROLE DBNAME PG_SERVICE_ACCOUNT INSTALL_PREFIX SRC WORK BUILD DATA LOCKS IDLE_STOP_MINUTES SOURCES APP_DBNAME"
    allowed = {"LAPLACE_" + name for name in names.split()}
    if machine.is_file():
        for line in machine.read_text().splitlines():
            name, _, value = line.partition("=")
            if name in allowed:
                config[name] = " ".join(shlex.split(value, comments=True))
    cpu = Path("/proc/cpuinfo").read_text().split("\n\n")[0]
    flags = next(line.split(":", 1)[1].split() for line in cpu.splitlines() if line.startswith("flags"))
    prefix = Path(config.get("LAPLACE_INSTALL_PREFIX", "/opt/laplace"))
    pg = Path(config.get("LAPLACE_PG_DIR", config.get("LAPLACE_PG_PREFIX", "/usr/local/pgsql")))
    paths = [prefix / path for path in ("bin/laplace", "app/cli/laplace", "app/cli/native/recipe-engine/bin/laplace",
             "share/laplace/tier0.bin", "share/laplace/tier0.flags", "share/laplace/highway.bin",
             "share/laplace/tier0.chess", "lib/libLaplaceNative.so")]
    paths += [pg / "bin/psql", Path("/usr/local/sbin/laplace-idle-stop")]
    services = ["tailscaled", "laplace-idle-stop.timer", config.get("LAPLACE_PGSERVICE", "pgdata")]
    facts = dict(host=host, os=platform.platform(), config=config,
                 cpu=next(line.split(":", 1)[1].strip() for line in cpu.splitlines() if line.startswith("model name")),
                 cpus=len(os.sched_getaffinity(0)), simd=[f for f in flags if f.startswith("avx")],
                 commands={c: shutil.which(c) for c in ["pg_config", "psql", "laplace", "icx", "dotnet", "tailscale"]},
                 installed={str(path): path.stat().st_size if path.is_file() else None for path in paths},
                 services={s: probe("systemctl", "is-active", s) for s in services},
                 runners=probe("systemctl", "list-units", "--type=service", "--state=running", "--no-legend",
                               "--plain", "actions.runner.*"),
                 tailnet=probe("tailscale", "ip", "-4"), storage=probe("df", "-h", "-x", "tmpfs", "-x", "devtmpfs"),
                 idle_policy=probe("systemctl", "show", "-p", "ExecStart", "--value", "laplace-idle-stop.service"))
    facts["progress"] = progress(Path(config.get("LAPLACE_WORK", "/repos/work")))
    facts["operations_journal"] = probe("journalctl", "--no-pager", "-b", "-t", "laplace-ops", "-n", "4", "-o", "cat")
    facts["logging"] = {name: probe("systemctl", "is-active", name) for name in
                        ("systemd-journald", "rsyslog", "google-cloud-ops-agent", "otelcol")}
    for key in ("SRC", "BUILD", "WORK"):
        root = Path(config.get("LAPLACE_" + key, "/repos/" + key.lower()))
        facts[key.lower()] = sorted(p.name for p in root.iterdir() if p.name.startswith("Laplace") and p.name != "Laplace-Refactor") if root.is_dir() else []
    if (pg / "bin/psql").is_file():
        for address in dict.fromkeys([config.get("LAPLACE_PGHOST", "/tmp"), "/tmp", "/var/run/postgresql"]):
            if not address.startswith("/"):
                continue
            sql = """SELECT json_build_object('db', current_database(), 'version', current_setting('server_version_num'),
                'extension',(SELECT extversion FROM pg_extension WHERE extname='laplace'),
                'available',(SELECT default_version FROM pg_available_extensions WHERE name='laplace'),
                'size',pg_database_size(current_database()),'entity',to_regclass('public.entity'),
                'databases',(SELECT json_agg(datname) FROM pg_database WHERE datname LIKE 'laplace%'))"""
            login = [str(pg / "bin/psql"), "-XwAtq", "-h", address, "-p", config.get("LAPLACE_PGPORT", "5432"),
                     "-U", config.get("LAPLACE_ROLE", "laplace")]
            for database in ("laplace", "postgres"):
                result = probe(*login, "-d", database, "-c", sql)
                if result:
                    facts["postgres"] = dict(json.loads(result), socket=address)
                    return facts
    return facts


if __name__ == "__main__":
    print(json.dumps(inspect(), indent=2))
