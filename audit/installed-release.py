"""Read only the release receipts, public service properties and SQL bindings."""
from pathlib import Path
import hashlib
import json
import socket
import subprocess
import sys


def command(*args):
    return subprocess.check_output(args, text=True, timeout=45).strip()


def digest(path):
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def read(path):
    return path.read_text().strip() if path.is_file() else None


def connector_digest(directory):
    files = {}
    for path in directory.rglob('*'):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            return None
        if path.is_file():
            files[path.relative_to(directory).as_posix()] = digest(path)
    if not {'laplace-uci-connect', 'laplace-uci-connect.dll', 'revision.txt'} <= files.keys():
        return None
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def database():
    query = """
    SELECT json_build_object('database',current_database(),'oid',db.oid,'server',current_setting('server_version'),
      'extension',e.extversion,'available',a.default_version,
      'bindings',count(*),'symbols',count(distinct p.prosrc),'modules',array_agg(distinct p.probin),
      'tables',array['entity'::regclass::oid,'physicality'::regclass::oid,
                     'attestation'::regclass::oid,'consensus'::regclass::oid],
      'cachePaths',json_build_object('tier0.bin', current_setting('laplace.tier0',true),
        'tier0.flags',current_setting('laplace.flags',true),'highway.bin',current_setting('laplace.highway',true),
        'tier0.chess',current_setting('laplace.chess',true),'tier0.routes',current_setting('laplace.routes',true)),
      'leaderboard',json_object_agg(p.pronargs,format_type(p.proallargtypes[array_position(p.proargnames,'mask')],null))
          FILTER (WHERE p.proname='laplace_leaderboard'))
    FROM pg_extension e JOIN pg_available_extensions a ON e.extname=a.name
    JOIN pg_depend d ON d.refclassid='pg_extension'::regclass AND d.refobjid=e.oid
      AND d.classid='pg_proc'::regclass AND d.deptype='e'
    JOIN pg_proc p ON p.oid=d.objid
    JOIN pg_database db ON db.datname=current_database()
    WHERE e.extname='laplace' AND p.prolang=(SELECT oid FROM pg_language WHERE lanname='c')
    GROUP BY db.oid,e.extversion,a.default_version
    """
    def sql(statement):
        return command('psql', '-XAtqw', '-h', '/tmp', '-U', 'laplace', '-d', 'laplace',
                       '-v', 'ON_ERROR_STOP=1', '-c', 'BEGIN READ ONLY; SET LOCAL statement_timeout=15000; '
                       + statement + '; COMMIT')
    db = json.loads(sql(query))
    if len(db['modules']) == 1:
        module = db['modules'][0]
        directory = (Path(command('pg_config', '--pkglibdir')) if module.startswith('$libdir/')
                     else Path('/opt/laplace/lib/postgresql/18'))
        name = Path(module).name
        db['moduleDigest'] = digest(directory / (name + '.so'))
        db['moduleMatches'] = bool(db['moduleDigest'] and name == 'laplace_' + db['moduleDigest'][:20])
    if sql("SELECT to_regprocedure('laplace_routes_fingerprint()') IS NOT NULL") == 't':
        db['routeFingerprint'] = sql("SELECT laplace_routes_fingerprint()")
    db['cacheDigests'] = {k: digest(Path(v)) if v else None for k, v in db['cachePaths'].items()}
    return db


host = socket.gethostname().split('.')[0]
if host != sys.argv[1]:
    raise SystemExit('Host identity mismatch')
root = Path('/opt/laplace/app')
receipt = root / '.laplace-runtime.sha256'
errors = []
for line in (read(receipt) or '').splitlines():
    expected, file = line.split(None, 1)
    if digest(root / file) != expected:
        errors.append(file)
services = ['laplace-api', 'laplace-mono-uci']
services += ['laplace-mcp', 'laplace-modular-mcp'] if host == 'hart-server' else ['laplace-mono-lichess']
units = {}
for unit in services:
    data = command('systemctl', 'show', unit, '-p', 'ActiveState', '-p', 'InvocationID', '-p',
                   'MainPID', '-p', 'ActiveEnterTimestamp')
    units[unit] = dict(line.split('=', 1) for line in data.splitlines())
connector = Path('/opt/laplace-uci/releases/current')
selected = connector.resolve()
payload = connector_digest(root / 'uci-connector')
report = dict(host=host, product=read(root / '.laplace-source-revision'),
              web=read(root / 'wwwroot/.laplace-web-source-revision'),
              operations=read(root / '.laplace-operations-revision'), services=units,
              receipt=digest(receipt), damaged=errors, lock=digest(root / '.laplace-components.tsv'),
              connector=selected.name, connectorDigest=payload, connectorPath=str(selected),
              connectorMatches=bool(payload and connector.is_symlink() and
                                    selected.parent == connector.parent / ('sha256-' + payload) and
                                    connector_digest(selected) == payload and connector.resolve() == selected),
              libraries={name: {part: digest(root / part / name)
                                for part in ['.', 'cli', 'mcp-runtime', 'uci', 'lichess-runtime', 'migrations']}
                         for name in ['liblaplace.so', 'liblaplace_engine_abi.so']},
              caches={name: digest(root / 'share/laplace' / name) for name in
                      ['tier0.bin', 'tier0.flags', 'tier0.flags.layout', 'highway.bin', 'tier0.chess', 'tier0.routes']})
if host == 'hart-server':
    modular = Path('/hosting/laplace/modular/current').resolve()
    report['modular'] = dict(path=str(modular), revisions=json.loads(read(modular / 'package.json'))['revisions'])
    report['database'] = database()
if report['receipt'] != digest(receipt):
    raise SystemExit('Release changed during inspection')
print(json.dumps(report))
