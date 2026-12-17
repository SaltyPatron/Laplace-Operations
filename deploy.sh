#!/bin/sh
# Build and deploy Laplace using independently prepared perf-cache artifacts.
# Generation, resource fetching and content admission are separate operations.
# Deployment builds the code, installs it, updates the database schema/settings and reports status.
#
#   ./deploy.sh                                      the database laplace.env names
#   LAPLACE_CONNINFO="... dbname=NAME" ./deploy.sh   another database; it is made if the server does not have it
#   ./deploy.sh drop                                 the database dropped first and made again, empty
#   ./deploy.sh as-is                                from the checkouts as they are, not brought to their upstream (after drop, with it)
#
# What it needs first: PostgreSQL 18 with PostGIS running, a role that may create databases and extensions, and the
# prepared perf-cache artifacts (README.md).
set -e
here=$(cd "$(dirname "$0")" && pwd)
. "$here/laplace.env"
. "$here/operation-lock.sh"
laplace_host_lock exclusive

# Never from old sources. A person's checkouts under $LAPLACE_SRC are kept current by nothing: a deployment from ones
# days behind builds an old engine, reads old recipes (roots that are no longer where the data is) and writes a highway
# with most of its types gone over the one the machine runs on. Each repository this builds from is brought to its
# upstream first; one that cannot be (changed files, commits of its own, an upstream that cannot be fetched) stops the
# deployment before anything is built. A checkout on no branch is an exact revision someone chose (the pipeline's): it
# is left as it is. ./deploy.sh as-is deploys what is here, and says so.
asis=; for a in "$@"; do [ "$a" = as-is ] && asis=1; done
if [ -z "$asis" ] && [ -z "${LAPLACE_DEPLOY_CURRENT:-}" ] && [ -z "${GITHUB_ACTIONS:-}" ]; then   # in a workflow the revisions are the run's own, checked out for it
  moved=
  for r in Laplace-Operations Laplace-Native Laplace-postgres Laplace-Engine; do
    d=$LAPLACE_SRC/$r; [ "$r" = Laplace-Operations ] && d=$here
    git -C "$d" rev-parse --git-dir >/dev/null 2>&1 || { echo "$d is not a git checkout: nothing says what revision it is (./deploy.sh as-is deploys it anyway)"; exit 1; }
    b=$(git -C "$d" symbolic-ref -q --short HEAD) || { echo "  $r: at $(git -C "$d" rev-parse --short=12 HEAD), on no branch: an exact revision, left as it is"; continue; }
    git -C "$d" rev-parse -q --verify '@{upstream}' >/dev/null 2>&1 || { echo "$d: $b follows no upstream (./deploy.sh as-is deploys it anyway)"; exit 1; }
    [ -z "$(git -C "$d" status --porcelain --untracked-files=no)" ] || { echo "$d has changed files:"; git -C "$d" status --short --untracked-files=no | head -10; echo "commit or drop them, or ./deploy.sh as-is"; exit 1; }
    was=$(git -C "$d" rev-parse HEAD)
    git -C "$d" fetch -q || { echo "$d: its upstream could not be fetched, so whether it is current is not known (./deploy.sh as-is deploys it anyway)"; exit 1; }
    git -C "$d" merge -q --ff-only '@{upstream}' || { echo "$d: $b has commits its upstream does not (./deploy.sh as-is deploys it anyway)"; exit 1; }
    now=$(git -C "$d" rev-parse HEAD)
    if [ "$was" = "$now" ]; then echo "  $r: at its upstream, $(echo "$now" | cut -c1-12) ($b)"
    else echo "  $r: brought from $(echo "$was" | cut -c1-12) to $(echo "$now" | cut -c1-12) ($b)"; [ "$r" = Laplace-Operations ] && moved=1; fi
  done
  [ -z "$moved" ] || { echo "  this script changed: running what arrived"; LAPLACE_DEPLOY_CURRENT=1 exec "$here/deploy.sh" "$@"; }
elif [ -n "$asis" ]; then echo "  deploying what is here, not checked against any upstream (as-is)"; fi
# one deployment per database at a time, whoever runs it (the operator, an agent): the second says so and leaves
db=$(echo "$LAPLACE_CONNINFO" | sed -n 's/.*dbname=\([^ ]*\).*/\1/p'); [ -w "$LAPLACE_LOCKS" ] || LAPLACE_LOCKS=$LAPLACE_WORK   # before setup.sh: this user's own
umask 002                                                                      # what this makes, every operator of the group may take up
lock=$LAPLACE_LOCKS/deploy-${db:-default}.lock
if [ -e "$lock" ] && [ ! -w "$lock" ]; then                                    # left by another operator without group write: theirs while it runs, stale after
  p=$(cat "$lock.pid" 2>/dev/null); if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then echo "a deployment of $db is already running (pid $p): this one leaves"; exit 3; fi
  rm -f "$lock" "$lock.pid"; fi
exec 9>>"$lock"
flock -n 9 || { echo "a deployment of $db is already running (pid $(cat "$lock.pid" 2>/dev/null)): this one leaves"; exit 3; }
echo $$ > "$lock.pid"
# never under an ingest: it rebuilds the program the ingest runs and changes the schema it writes into
ingest=$LAPLACE_LOCKS/ingest-${db:-default}.lock
if [ -e "$ingest" ] && ! flock -n "$ingest" true 2>/dev/null; then echo "an ingest of $db is running (pid $(cat "$ingest.pid" 2>/dev/null)): this deployment leaves: run it again when the ingest is done"; exit 3; fi
. "$here/operation-events.sh"
laplace_operation_start deploy
# Refuse missing artifacts before changing the database, including an explicit drop.
if [ -n "${LAPLACE_PREPARED_INPUTS:-}" ]; then
  GITHUB_ENV=/dev/null python3 "$LAPLACE_SRC/Laplace-Native/scripts/ci-inputs.py" verify "$LAPLACE_PREPARED_INPUTS"
else
  for artifact in "$LAPLACE_TIER0" "${LAPLACE_FLAGS:-${LAPLACE_TIER0%.bin}.flags}" "${LAPLACE_FLAGS:-${LAPLACE_TIER0%.bin}.flags}.layout" "$LAPLACE_HIGHWAY"; do
    [ -s "$artifact" ] || { echo "missing deployment artifact: $artifact; install verified Native caches separately (README.md)"; exit 1; }
  done
fi
# An Engine-only installation may have no application. Once an application schema
# is selected, never mix its grants with another revision or skip a partial pair.
sub_schema=
for cand in "${LAPLACE_INSTALL_PREFIX:-/opt/laplace}/app/migrations/db/schema" "$LAPLACE_SRC/Laplace/db/schema"; do
  [ -d "$cand" ] || continue
  for name in 10_substrate.sql 20_substrate_grants.sql; do
    if [ ! -f "$cand/$name" ] || [ ! -s "$cand/$name" ]; then
      echo "Missing substrate SQL before deployment: $cand/$name" >&2
      exit 1
    fi
  done
  sub_schema=$cand
  break
done
# ./deploy.sh drop: the database dropped and made again, empty, before it is deployed: by the role, which may drop
# databases, never by root (the cluster itself is setup.sh drop's, run by a person)
if [ "${1:-}" = drop ]; then
  [ -n "$db" ] && [ "$db" != postgres ] || { echo "deploy.sh drop: LAPLACE_CONNINFO names no database of Laplace's"; exit 2; }
  psql -X "$(echo "$LAPLACE_CONNINFO" | sed 's/dbname=[^ ]*/dbname=postgres/')" -v ON_ERROR_STOP=1 -qc "DROP DATABASE IF EXISTS \"$db\" WITH (FORCE)" || exit 1
  for _jdir in "$LAPLACE_WORK/logs/ingest/runs" "$LAPLACE_WORK"/clients/*/laplace/logs/ingest/runs "$LAPLACE_WORK"/clients/*/logs/ingest/runs "$LAPLACE_WORK"/agents/*/logs/ingest/runs; do
    [ -d "$_jdir" ] && find "$_jdir" -maxdepth 1 -type f -name '*.jsonl' -delete 2>/dev/null || true
  done
  mkdir -p "$LAPLACE_WORK/logs/ingest" 2>/dev/null && date -u +%Y-%m-%dT%H:%M:%SZ > "$LAPLACE_WORK/logs/ingest/.db-epoch" 2>/dev/null || true
  echo "=== $db dropped: it is made again below"
fi
install_prepared_inputs() (
  prepared=$1
  flags=${LAPLACE_FLAGS:-${LAPLACE_TIER0%.bin}.flags}
  fresh=
  trap '[ -z "$fresh" ] || rm -f -- "$fresh"' EXIT
  for mapping in "tier0.bin|$LAPLACE_TIER0" "tier0.flags|$flags" "tier0.flags.layout|$flags.layout" "tier0.highway|$LAPLACE_HIGHWAY"; do
    name=${mapping%%|*}; target=${mapping#*|}
    mkdir -p "$(dirname "$target")" || return
    # Preserve the installed inode and timestamp only after checking bytes and
    # the deployment's existing mode. Changed artifacts still replace by rename.
    if [ -f "$target" ] && [ ! -L "$target" ] &&
       [ "$(stat -c '%a' -- "$target")" = 664 ] && cmp -s -- "$prepared/$name" "$target"; then
      continue
    fi
    fresh=$(mktemp "$target.XXXXXX") || return
    cp -- "$prepared/$name" "$fresh" || return
    chmod 664 "$fresh" || return
    mv -f -- "$fresh" "$target" || return
    fresh=
  done
)

laplace_step tune-pg    bash "$here/tune-pg.sh"                          # the server's settings: apply, reload, check. a drift fails the deploy
laplace_step build      "$here/build.sh" install

# build.sh install placed Laplace-postgres in $LAPLACE_PG_DIR ($system/$libdir).
# Clear any per-database override (such as an older monorepo prefix) that would shadow it,
# and rebind existing extension functions to the newly installed module before ALTER EXTENSION UPDATE.
reset_extension_paths() {
  [ -n "$db" ] || return 0
  mod=$(sed -n "s/^module_pathname *= *'\([^']*\)'.*/\1/p" "$LAPLACE_PG_DIR/share/extension/laplace.control" 2>/dev/null | head -1)
  present=
  if [ -n "$mod" ]; then
    present=$(psql -X "$(echo "$LAPLACE_CONNINFO" | sed 's/dbname=[^ ]*/dbname=postgres/')" -v ON_ERROR_STOP=1 -v db="$db" -Atq <<'SQL'
SELECT 1 FROM pg_database WHERE datname = :'db';
SQL
    )
  fi
  if [ "$present" = 1 ]; then
    # Rebind existing C functions to the newly installed $libdir module BEFORE resetting
    # dynamic_library_path, so old type input functions (e.g. blake3_in in /opt/laplace/...)
    # stay resolvable while laplace_restore_function_bindings() rewrites pg_proc.
    psql -X "$LAPLACE_CONNINFO" -v ON_ERROR_STOP=1 -v mod="$mod" -q <<'SQL'
SET dynamic_library_path = '$libdir:/opt/laplace/lib/postgresql/18';
SELECT format(
  'CREATE OR REPLACE FUNCTION %I.laplace_restore_function_bindings() RETURNS void LANGUAGE c AS %L, %L; SELECT %I.laplace_restore_function_bindings();',
  n.nspname, :'mod', 'laplace_restore_function_bindings', n.nspname
)
FROM pg_extension e
JOIN pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'laplace' \gexec
SQL
  fi
  psql -X "$(echo "$LAPLACE_CONNINFO" | sed 's/dbname=[^ ]*/dbname=postgres/')" -v ON_ERROR_STOP=1 -v db="$db" -q <<'SQL'
SELECT format('ALTER DATABASE %I RESET extension_control_path', datname) FROM pg_database WHERE datname = :'db' \gexec
SELECT format('ALTER DATABASE %I RESET dynamic_library_path', datname) FROM pg_database WHERE datname = :'db' \gexec
SQL
}
laplace_step pg-paths   reset_extension_paths

# Generation is owned by Native verification. Delivery installs that verified closure
# after building the readers, keeping the declared permanent paths used by services.
if [ -n "${LAPLACE_PREPARED_INPUTS:-}" ]; then
  flags=${LAPLACE_FLAGS:-${LAPLACE_TIER0%.bin}.flags}
  laplace_step prepared-tier0 env LAPLACE_TIER0="$LAPLACE_PREPARED_INPUTS/tier0.bin" LAPLACE_FLAGS="$LAPLACE_PREPARED_INPUTS/tier0.flags" LAPLACE_HIGHWAY="$LAPLACE_PREPARED_INPUTS/tier0.highway" laplace text a
  laplace_step prepared-highway env LAPLACE_TIER0="$LAPLACE_PREPARED_INPUTS/tier0.bin" LAPLACE_FLAGS="$LAPLACE_PREPARED_INPUTS/tier0.flags" LAPLACE_HIGHWAY="$LAPLACE_PREPARED_INPUTS/tier0.highway" laplace highway --fingerprint
  install_prepared_inputs "$LAPLACE_PREPARED_INPUTS"
fi
# Every deployment: build_grammars.sh reuses each grammar whose inputs and binary match its stamp, and rebuilds a changed
# one (it was built only into an empty directory, so a grammar change never reached the host).
laplace_step grammars "$LAPLACE_SRC/Laplace-Engine/tools/build_grammars.sh" "$LAPLACE_GRAMMAR_SRC" "$LAPLACE_GRAMMARS"   # compiled grammar dependencies; no resource admission
laplace_step highway-fingerprint laplace highway --fingerprint
modular_manifest=$(python3 "$here/installation/modular.py" select --database "$db")
if [ -n "$modular_manifest" ]; then
  # The modular installer binds PostgreSQL to its immutable release and rolls
  # that selection back with failed activation. A build must not replace those
  # server paths with its temporary prepared-input locations.
  laplace_step deploy   laplace deploy --prepare
else
  laplace_step deploy   laplace deploy --configure-server-cache
fi
if [ -n "$modular_manifest" ]; then
  laplace_step modular-grants python3 -c 'import importlib.util,sys; from pathlib import Path; spec=importlib.util.spec_from_file_location("m",Path(sys.argv[1])/"installation/modular.py"); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); cfg=m.installed_configuration(m.config_load(sys.argv[2])); m.sql(cfg,m.grants(cfg))' "$here" "$modular_manifest"
fi
if [ -n "$sub_schema" ]; then
  laplace_step substrate-schema psql -X -w "$LAPLACE_CONNINFO" -v ON_ERROR_STOP=1 -1 -q \
    -f "$sub_schema/10_substrate.sql" -f "$sub_schema/20_substrate_grants.sql"
fi
if [ -n "$modular_manifest" ]; then
  echo 'Database infrastructure prepared; modular activation and compatibility readback are required next.'
else
  laplace_step status laplace status
fi
ss -ltn 2>/dev/null | grep -q "0.0.0.0:5432\|\*:5432" || echo "
The server listens on localhost only: sudo ./setup.sh declares the machine, this among it (the one step that needs root)."
echo; echo "=== done   $(date -u +%H:%M:%S)   $laplace_operation_id"
