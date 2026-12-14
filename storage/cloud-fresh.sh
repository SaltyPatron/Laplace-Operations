#!/usr/bin/env bash
# Prepare an empty substrate with the installed release before switching the offline
# cloud host. Retain the old database by OID. Never disconnect clients or drop data.
set -euo pipefail
[[ $(hostname -s) == hart-cloud && $(id -un) == laplace-runner ]]
[[ $(findmnt -nro SOURCE -T /data/pgdata) == /dev/mapper/vg--cloud-lv--postgres ]]
export LAPLACE_BUILD=/repos/build/agents/Laplace LAPLACE_WORK=/repos/work/agents/Laplace
cd "$LAPLACE_WORK/Laplace/Laplace"
[[ $(git rev-parse HEAD) == "$(cat /opt/laplace/lib/.laplace-source-revision)" ]]
git diff --quiet HEAD --
export LAPLACE_OPERATIONS="$PWD/.ci-dependencies/Laplace-Operations"
export LAPLACE_NATIVE="$PWD/.ci-dependencies/Laplace-Native"
export LAPLACE_RECIPE_ENGINE_SOURCE="$PWD/.ci-dependencies/Laplace-Engine"
export LAPLACE_POSTGRES_SOURCE="$PWD/.ci-dependencies/Laplace-postgres"
export LAPLACE_DBNAME=laplace_seed LAPLACE_PGHOST=/tmp LAPLACE_PGPORT=5432 LAPLACE_DATABASE_ROLE=laplace
export LAPLACE_CONNINFO='host=/tmp dbname=laplace_seed user=laplace'
unset LAPLACE_SUBSTRATE_RECREATE DATABASE_URL
source deploy/linux/host-lock.sh
host_lock_hold exclusive 8 /run/lock/laplace/host-resource.lock 0
admin() { /usr/local/pgsql/bin/psql -XwAtq -v ON_ERROR_STOP=1 -h /tmp -p 5432 -U laplace -d postgres "$@"; }
oid=$(admin -c "SELECT oid FROM pg_database WHERE datname='laplace' AND datdba='laplace'::regrole AND datallowconn")
[[ $oid =~ ^[0-9]+$ ]]
[[ $(admin -c "SELECT count(*) FROM pg_database WHERE datname='laplace_before_$oid'") == 0 ]]
candidate=$(admin -c "SELECT oid FROM pg_database WHERE datname='laplace_seed'")
[[ $candidate == "${1:-}" ]] || { echo "Existing candidate needs an explicit matching OID" >&2; exit 1; }
if [[ -n $candidate ]]; then
    [[ $(admin -d laplace_seed -c "SELECT current_setting('laplace.tier0')='/opt/laplace/share/laplace/tier0.bin' AND NOT EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p'))") == t ]]
fi
[[ $(admin -c "SELECT count(*) FROM pg_stat_activity WHERE datid=$oid AND backend_type='client backend'") == 0 ]]
source deploy/linux/site.sh database extensions
[[ $PGHOST == /tmp && $PGDATABASE == laplace_seed && $PGUSER == laplace ]]
migrations substrate-up --connection-string "$LAPLACE_DB"
migrations substrate-status --connection-string "$LAPLACE_DB"
[[ $(sql -c "SELECT current_database(),inet_server_addr() IS NULL,NOT EXISTS(SELECT FROM attestation),NOT EXISTS(SELECT FROM consensus)") == 'laplace_seed|t|t|t' ]]
[[ $(sql -c "SELECT laplace_fingerprint(),laplace_highway_fingerprint()") == "$(sql -d laplace -c "SELECT laplace_fingerprint(),laplace_highway_fingerprint()")" ]]
admin <<SQL
BEGIN;
SET LOCAL lock_timeout='5s';
ALTER DATABASE laplace RENAME TO laplace_before_$oid;
ALTER DATABASE laplace_before_$oid ALLOW_CONNECTIONS false;
ALTER DATABASE laplace_seed RENAME TO laplace;
COMMIT;
SELECT datname, oid, datallowconn, pg_database_size(oid) FROM pg_database
 WHERE datname IN ('laplace','laplace_before_$oid') ORDER BY datname;
SQL
