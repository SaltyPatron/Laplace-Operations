"""Compare deterministic outputs of installed clients and populated PostgreSQL servers."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess

OPS = Path(__file__).resolve().parents[1]
INSTALL = OPS / "installation"
CASES = ("a", "犬", "King", "king", "café", "cafe\u0301", "255", "the cat sat on the mat",
         "犬 café 255", "العربية 中文", "a_b.c'd", "👩\u200d💻", "a  b\r\nc")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def run(args, env=None, sql=None):
    result = subprocess.run(args, env=env, input=sql, text=True, encoding="utf-8",
                            capture_output=True, timeout=45)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed ({result.returncode}): {result.stderr[:400]}")
    return result.stdout.strip()


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as data:
        for block in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verified_release(selected, release, engine, artifacts):
    """Verify both the lease entry point and the native executable that answered."""
    manifest = read_json(release / "package.json")
    revisions = manifest.get("revisions")
    if manifest.get("schema") != "laplace.modular-package/v1" or not revisions:
        raise ValueError("Missing installed package metadata")
    if "revisions" in selected and selected["revisions"] != revisions:
        raise ValueError("Installed release metadata disagrees with the operator client")
    identity = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    if release.name != identity:
        raise ValueError("Package identity differs from selected release")
    actual = Path(selected["executable"])
    if actual not in (engine, release / "libexec" / engine.name):
        raise ValueError("Installed client did not execute the selected engine")
    if "resolved" in selected:
        for key, path in artifacts.items():
            if Path(selected["resolved"][key]).resolve(strict=True) != path.resolve(strict=True):
                raise ValueError(f"Operator and package select different {key} files")
    for path in dict.fromkeys([engine, actual, *artifacts.values(), release / "share/firmware/program.firmware"]):
        if (not path.resolve(strict=True).is_relative_to(release) or
                manifest["files"].get(path.relative_to(release).as_posix()) != sha256(path)):
            raise ValueError(f"Installed artifact differs from package: {path.name}")
    return revisions


def desktop():
    config = read_json(INSTALL / "hart-desktop-operator.json")
    target, = (t for t in config["targets"] if t.get("authentication") == "sspi")
    launcher = Path(os.environ["LOCALAPPDATA"]) / "Laplace/bin/laplace.cmd"
    selected = json.loads(run([str(launcher), "--where"]))
    if selected["database_host"].lower() != target["host"].lower() or selected["database_role"] != config["role"]:
        raise ValueError("Installed client does not select the declared Windows database and role")
    installation = read_json(Path(selected["installation"]))
    release = Path(installation["release"]).resolve(strict=True)
    if (release != Path(selected["release"]).resolve(strict=True) or
            release.parent != (Path(installation["prefix"]) / "releases").resolve(strict=True) or
            selected["database"] != installation["database"] or int(target["port"]) != int(installation["port"])):
        raise ValueError("Installed client and desktop deployment disagree")
    engine = release / "bin/laplace.exe"
    artifacts = {k: Path(installation[k]) for k in ("tier0", "flags", "highway")}
    revisions = verified_release(selected, release, engine, artifacts)
    return dict(host=target["host"], engine=engine, revisions=revisions, artifacts=artifacts,
                psql=Path(target["prefix"]) / "bin/psql.exe", db=selected["database"],
                address=target["host"], port=target["port"], role=config["role"],
                connection={"PGSSLMODE": "verify-full", "PGREQUIREAUTH": "sspi",
                            "PGSSLROOTCERT": str(Path(config["state"]) / "hart-desktop-postgresql.crt")})


def linux_files(host):
    files = ["acceptance/installed_parity.py", f"installation/{host}.json"]
    if host == "hart-server":
        files.append("installation/hart-server-modular.json")
    return files


def modular_client(db):
    """Pin the active operator release, independent of the product server prefix."""
    user = db["operator_client"]
    selected = json.loads(run([user["command"], "--where"]))
    current = (Path(db["prefix"]) / "current").resolve(strict=True)
    release = Path(selected["release"]).resolve(strict=True)
    engine = release / "bin/laplace"
    if (release != current or not release.is_relative_to(Path(db["prefix"]).resolve()) or
            selected["installation"] != db["installed_config"] or
            selected["database"] != db["database"] or selected["database_host"] != db["socket"] or
            selected["database_role"] != user["role"]):
        raise ValueError("Installed client does not select the declared modular release, database and role")
    host = read_json(Path(selected["installation"]))
    if any(host[key] != db[key] for key in ("host", "prefix", "socket", "port", "database")):
        raise ValueError("Active installation disagrees with the declared staging target")
    share = release / "share"
    artifacts = {"tier0": share / "prepared/tier0.bin", "flags": share / "prepared/tier0.flags",
                 "highway": share / "prepared/tier0.highway"}
    revisions = verified_release(selected, release, engine, artifacts)
    return dict(engine=engine, share=share, artifacts=artifacts, revisions=revisions,
                data=selected["data"], models=selected["inputs"]["models"],
                connection={"LD_LIBRARY_PATH": str(release / "lib")}, role=user["role"],
                port=db["port"], release=release)


def linux(host):
    setup = read_json(INSTALL / f"{host}.json")
    db = read_json(INSTALL / "hart-server-modular.json") if host == "hart-server" else setup
    machine = setup["machine"]
    prefix = Path(machine["LAPLACE_INSTALL_PREFIX"])
    share = prefix / "share/laplace"
    config = dict(host=setup["host"], prefix=prefix,
                  psql=Path(machine["LAPLACE_PG_DIR"]) / "bin/psql", db=db["database"],
                  address=db["socket"], sources=setup.get("required_sources", []))
    if host == "hart-server":
        return dict(config, **modular_client(db))
    return dict(config, engine=prefix / "bin/laplace", share=share, release=prefix,
                artifacts={"tier0": share / "tier0.bin", "flags": share / "tier0.flags",
                           "highway": share / "highway.bin"},
                port=machine["LAPLACE_PGPORT"], role=machine["LAPLACE_ROLE"],
                data="/vault/Data", models="/vault/models", connection={"LD_LIBRARY_PATH": str(prefix / "lib")})


def cache_fingerprints(engine, env):
    tier0, = re.findall(r"^tier 0 +([a-f0-9]{64})$", run([engine, "text", CASES[0]], env), re.M)
    highway, = re.findall(r"^fingerprint +([a-f0-9]{64})$", run([engine, "highway", "--fingerprint"], env), re.M)
    return tier0, highway


def measure(config):
    host = socket.gethostname().split(".")[0].lower()
    if host != config["host"].lower() or config["db"] != "laplace":
        raise ValueError("Wrong host or substrate for the declared installation")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "LAPLACE_"))}
    env.update(config["connection"], PGCONNECT_TIMEOUT="10", PGCLIENTENCODING="UTF8",
               PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=15000")
    for name, path in config["artifacts"].items():
        env["LAPLACE_" + name.upper()] = str(path)
    if "share" in config:
        share = config["share"]
        env.update(LAPLACE_FIRMWARE=str(share / "firmware/program.firmware"),
                   LAPLACE_MANIFEST=str(share / "manifest"), LAPLACE_RECIPES=str(share / "recipes"))
    engine = str(config["engine"])
    segments = [json.loads(run([engine, "text", "--segments", sample], env)) for sample in CASES]
    ids = [s["entity"] for s in segments]
    if any(not re.fullmatch("[a-f0-9]{32}", v) for v in ids) or len(set(ids)) != len(ids):
        raise ValueError("Invalid or collapsed identities in distinct text cases")
    if any(not s["segments"] for s in segments):
        raise ValueError("Empty decomposition")
    tier0, highway = cache_fingerprints(engine, env)
    # Leaves can live solely in the ROM. Send identical UTF-8 bytes to both
    # extension builds, including embedded CRLF, independently of corpus coverage.
    inputs = ",".join(f"({i},convert_from(decode('{s.encode().hex()}','hex'),'UTF8'))"
                      for i, s in enumerate(CASES))
    sql = f"""
    SELECT json_build_object(
        'database', current_database(), 'version', current_setting('server_version_num'),
        'extension', extversion, 'tier0', laplace_fingerprint(), 'highway', laplace_highway_fingerprint(),
        'populated', EXISTS(SELECT FROM entity) AND EXISTS(SELECT FROM physicality)
           AND EXISTS(SELECT FROM attestation WHERE claim<>witness) AND EXISTS(SELECT FROM consensus),
        'points', (SELECT json_agg(json_build_array(laplace_id(s)::text,
                    encode(laplace_coord_ewkb(s),'hex'),laplace_hilbert(s)) ORDER BY i)
                   FROM (VALUES {inputs}) AS inputs(i,s)))
    FROM pg_extension WHERE extname='laplace';
    """
    psql = [str(config["psql"]), "-XwAtq", "-v", "ON_ERROR_STOP=1", "-h", config["address"],
            "-p", str(config["port"]), "-U", config["role"], "-d", config["db"], "-f", "-"]
    database = json.loads(run(psql, env, sql))
    if (database["database"] != config["db"] or int(database["version"]) // 10000 != 18
            or not database["populated"] or len(database["points"]) != len(CASES)):
        raise ValueError(f"{host} did not return the required populated PostgreSQL 18 substrate and probe outputs")
    for sample, entity, (sql_id, ewkb, key) in zip(CASES, ids, database["points"]):
        if entity != sql_id or not ewkb or len(ewkb) != 74 or key is None:
            raise ValueError(f"{host} SQL/CLI mismatch on {sample!r}: {entity} vs {sql_id}, EWKB={ewkb}, key={key}")
    if (tier0, highway) != (database["tier0"], database["highway"]):
        raise ValueError(f"{host} native and database fingerprints disagree")
    witnesses = {}
    for source in config.get("sources", []):
        recipe = config["share"] / "recipes" / source / "source"
        name, = re.findall("^witness (.+)$", recipe.read_text(), re.M)
        witness = run(psql, env, f"""
            SELECT w.witness FROM laplace_witnesses_named() w
            WHERE w.name=convert_from(decode('{name.encode().hex()}','hex'),'UTF8')
              AND EXISTS (SELECT FROM attestation a WHERE a.witness=w.witness AND a.claim<>a.witness);
        """)
        if not re.fullmatch("[0-9a-f]{32}", witness):
            raise ValueError(f"Expected one attesting source trunk for {source} on {host}")
        witnesses[source] = witness
    cpu = platform.processor()
    if platform.system() == "Linux":
        cpu = next((v.split(":", 1)[1].strip() for v in Path("/proc/cpuinfo").read_text().splitlines()
                    if v.startswith("model name")), cpu)
    return dict(host=host, os=platform.system(), cpu=cpu, engine=engine, engine_sha256=sha256(config["engine"]),
                revisions=config.get("revisions"), pg_version=database["version"], extension=database["extension"],
                witnesses=witnesses,
                results=dict(artifacts={k: sha256(p) for k, p in config["artifacts"].items()},
                             tier0=tier0, highway=highway, points=database["points"],
                             segments=dict(zip(CASES, segments))))


def differences(first, second, path=""):
    if isinstance(first, dict) and isinstance(second, dict):
        for key in sorted(set(first) | set(second)):
            yield from differences(first.get(key), second.get(key), f"{path}/{key}")
    elif isinstance(first, list) and isinstance(second, list) and len(first) == len(second):
        for i, (a, b) in enumerate(zip(first, second)):
            yield from differences(a, b, f"{path}/{i}")
    elif type(first) != type(second) or first != second:
        yield path
