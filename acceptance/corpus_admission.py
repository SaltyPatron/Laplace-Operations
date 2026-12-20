"""Reconcile every declared source with the native plan, app journal and live registry.

Run on the desktop from the configured dev shell. Input discovery is read-only.
A registration identifies a witness. It does not certify per-record extraction.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from corpus_effect import registry, verified_target
from corpus_plan import read_list, check_order, summarize
from grounding import sha256


JOURNAL = """WITH latest AS MATERIALIZED (
 SELECT DISTINCT ON (source_name) run_id,source_name,status,phase,files_done,files_total,
        entities,physicalities,attestations,attestations_measured,started_at,ended_at
 FROM app.ingest_runs ORDER BY source_name,started_at DESC,run_id DESC
), files AS (
 SELECT f.run_id, count(*) AS receipts, count(f.file_id) AS identified,
        count(*) FILTER (WHERE f.status='running') AS running_files
 FROM app.ingest_run_files f JOIN latest l USING (run_id) GROUP BY f.run_id
)
SELECT coalesce(json_agg(t),'[]') FROM (
 SELECT l.*,coalesce(f.receipts,0) AS receipts,coalesce(f.identified,0) AS identified,
        coalesce(f.running_files,0) AS running_files
 FROM latest l LEFT JOIN files f USING (run_id)) t"""

TESTIMONY = """SELECT coalesce(json_object_agg(witness::text,n),'{}') FROM (
 SELECT witness,count(*) FILTER (WHERE games>0) AS n FROM attestation GROUP BY witness) t"""


def reconcile(catalog, listing, plan, runs, registered, recipes):
    rows = read_list()
    sources = {x['name']: x for x in catalog}
    order = [v.split('#')[0].strip() for v in (recipes/'order').read_text(encoding='utf8').splitlines()]
    named = [k for k in order if k]
    if len(sources) != len(catalog) or list(sources) != listing:
        raise ValueError('Duplicate sources or catalog/list disagreement')
    if {p.parent.name for p in recipes.glob('*/source')} != set(sources):
        raise ValueError('Catalog and recipe directories disagree')
    if named != [s for s in listing if s in named] or any(
            not sources[s]['opt_in'] for s in listing if s not in named):
        raise ValueError('Native and declared source orders disagree')
    check_order(rows, sources)
    statuses = summarize(plan.splitlines(), listing)
    missing = [k for k, entry in statuses.items() if entry["status"] == "unreported"]
    if missing:
        raise ValueError(f'Missing native plan entries {missing}')
    last = {r['source_name']: r for r in runs}
    by_source = {}
    for witness, info in registered.items():
        by_source.setdefault(info['source'], []).append(dict(
            id=witness, lineage=info['lineage'], testimony=info['testimony']))
    for row in rows:
        name = row['source']
        src = sources[name]
        journal = last.get(name)
        if journal and not journal['attestations_measured']:
            journal = dict(journal, attestations=None)
        yield dict(**row, foundation=src['foundation'], opt_in=src['opt_in'],
                   plan=statuses[name]['status'], coverage=statuses[name],
                   recipes=len(src['recipes']), last_run=journal,
                   registrations=by_source.get(name, []) if row['purpose'] != 'local' else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--recipes', type=Path, required=True)
    parser.add_argument('--app-database', required=True)
    args = parser.parse_args()
    args.host = args.reader = args.release_root = None
    config, engine, _, env, _, query, server = verified_target(args)
    recipes = args.recipes.resolve(strict=True)
    env.update({k: v for k, v in os.environ.items() if k.startswith('LAPLACE_') and
                k in ('LAPLACE_DATA', 'LAPLACE_SRC', 'LAPLACE_MODELS', 'LAPLACE_CHESS_GAMES', 'LAPLACE_FIDE_LINKS_DIR')})
    env['LAPLACE_RECIPES'] = str(recipes)
    def native(*args, check=True):
        return subprocess.run([engine, *args], stdout=subprocess.PIPE, text=True, encoding='utf8',
                              stderr=subprocess.STDOUT if '--plan' in args else None,
                              env=env, check=check)
    metadata = json.loads(native('sources', '--catalog').stdout)
    catalog = metadata['sources']
    listing = native('ingest', '--list-sources').stdout.splitlines()
    plan = native('ingest', '--plan', check=False)
    if not re.fullmatch(r'[\w.-]+', args.app_database):
        parser.error('Expected an application database name')
    app = subprocess.run([config['psql'], '-XwAtq', '-v', 'ON_ERROR_STOP=1', '-h', config['address'],
                          '-p', str(config['port']), '-U', config['role'], '-d', args.app_database, '-f', '-'],
                         text=True, encoding='utf8', input=JOURNAL, stdout=subprocess.PIPE, env=env, check=True)
    registered = registry(query, recipes)
    counts = query(TESTIMONY)
    for witness, info in registered.items():
        if witness not in counts:
            raise ValueError(f'Registry changed during admission check: {witness}')
        info['testimony'] = counts[witness]
    records = list(reconcile(catalog, listing, plan.stdout, json.loads(app.stdout), registered, recipes))
    print(json.dumps(dict(server=server, host=config['host'], engine=sha256(engine),
                          plan_exit=plan.returncode, shared_formats=metadata['formats'], sources=records)))
    return plan.returncode or int(any(
        (j := r['last_run']) and (j['status'] == 'failed' or
        (j['status'] == 'completed' and (j['running_files'] or j['receipts'] < j['files_done'] or
         (j['attestations'] and r['registrations'] == []))))
        for r in records))


if __name__ == '__main__':
    raise SystemExit(main())
