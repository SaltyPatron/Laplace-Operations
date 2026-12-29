#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${TMPDIR:?use build scratch storage}"
work=$(mktemp -d "$TMPDIR/deployment-artifacts.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin" "$work/locks" "$work/work" "$work/grammars" "$work/installation"
mkdir -p "$work/pg/share/extension"
echo "module_pathname = 'laplace_generation'" > "$work/pg/share/extension/laplace.control"
cp "$ROOT/deploy.sh" "$work/deploy.sh"
cp "$ROOT/operation-lock.sh" "$ROOT/operation-events.sh" "$work/"
printf '%s\n' '#!/bin/sh' 'cat >> "$FIXTURE/events"' > "$work/bin/logger"
chmod +x "$work/bin/logger"
cp "$ROOT/machine-env.py" "$work/machine-env.py"
cp "$ROOT/installation/modular.py" "$ROOT/installation/modular_steps.py" "$ROOT/installation/database.py" "$work/installation/"
printf '' > "$work/machine.env"
printf 'grammar\n' > "$work/grammars/fixture"
cat > "$work/laplace.env" <<'ENV'
export LAPLACE_CONNINFO='dbname=fixture' LAPLACE_INSTALL_PREFIX="$FIXTURE/installed" LAPLACE_PG_DIR="$FIXTURE/pg"
export LAPLACE_TIER0="$FIXTURE/tier0.bin" LAPLACE_HIGHWAY="$FIXTURE/tier0.highway"
export LAPLACE_WORK="$FIXTURE/work" LAPLACE_LOCKS="$FIXTURE/locks"
export LAPLACE_GRAMMAR_SRC="$FIXTURE/grammar-src"
export LAPLACE_GRAMMARS="$FIXTURE/grammars" LAPLACE_SRC="$FIXTURE/src"
export LAPLACE_MACHINE_ENV="$FIXTURE/machine.env" LAPLACE_MODULAR_MANIFEST="${FIXTURE_MANIFEST:-}"
export PATH="$FIXTURE/bin:$PATH"
ENV
mkdir -p "$work/src/Laplace-Engine/tools"
cat > "$work/src/Laplace-Engine/tools/build_grammars.sh" <<'STUB'
#!/bin/sh
[ "$#" = 2 ] && [ "$1" = "$FIXTURE/grammar-src" ] && [ "$2" = "$FIXTURE/grammars" ] || exit 92
printf 'build grammars\n' >> "$CALL_LOG"
STUB
chmod +x "$work/src/Laplace-Engine/tools/build_grammars.sh"
for command in tune-pg.sh build.sh; do
  cat > "$work/$command" <<'STUB'
#!/bin/sh
printf '%s %s\n' "$(basename "$0")" "$*" >> "$CALL_LOG"
STUB
  chmod +x "$work/$command"
done
cat > "$work/bin/laplace" <<'STUB'
#!/bin/sh
printf 'laplace %s\n' "$*" >> "$CALL_LOG"
if [ "$1" = deploy ]; then
  case "$PGOPTIONS" in *'extension_control_path=$system'*'dynamic_library_path=$libdir:/opt/laplace/lib/postgresql/18'*) ;; *) exit 91 ;; esac
  if [ "${FAIL_UPGRADE:-}" = 1 ]; then exit 92; fi
fi
case "$*" in 'highway --fingerprint'|'deploy --configure-server-cache'|'deploy --prepare'|status) exit 0;; *) exit 90;; esac
STUB
cat > "$work/bin/psql" <<'STUB'
#!/bin/sh
if [ "$*" = '-X dbname=fixture -v ON_ERROR_STOP=1 -v db=fixture -v mod=laplace_generation -1 -q' ]; then
  query=$(cat)
  [ "$(printf '%s\n' "$query" | grep -c 'ALTER DATABASE %I RESET')" = 2 ] || exit 89
  case "$query" in *'RESET extension_control_path'*'RESET dynamic_library_path'*) ;; *) exit 88 ;; esac
  printf 'reset extension paths\n' >> "$CALL_LOG"
  exit 0
fi
if [ "$*" = "-X -w dbname=fixture -v ON_ERROR_STOP=1 -1 -q -f $FIXTURE/src/Laplace/db/schema/10_substrate.sql -f $FIXTURE/src/Laplace/db/schema/20_substrate_grants.sql" ]; then
  printf 'substrate schema and grants\n' >> "$CALL_LOG"
  exit 0
fi
if [ "${ALLOW_GRANTS:-}" = 1 ]; then cat >/dev/null; printf 'modular grants\n' >> "$CALL_LOG"; exit 0; fi
printf 'UNEXPECTED database mutation\n' >> "$CALL_LOG"
exit 91
STUB
chmod +x "$work/bin/laplace" "$work/bin/psql"
export FIXTURE="$work" CALL_LOG="$work/calls"
artifacts=(tier0.bin tier0.flags tier0.flags.layout tier0.highway)
for artifact in "${artifacts[@]}"; do printf 'prepared\n' > "$work/$artifact"; done
bash "$work/deploy.sh" as-is > "$work/output" 2>&1 || { cat "$work/output"; exit 1; }
cat > "$work/expected" <<'EXPECTED'
tune-pg.sh 
build.sh install
build grammars
laplace highway --fingerprint
laplace deploy --configure-server-cache
reset extension paths
laplace status
EXPECTED
diff -u "$work/expected" "$CALL_LOG"
test ! -e "$work/work/logs/deploy"
python3 - "$work/events" <<'PY'
import json,sys
events=[json.loads(line) for line in open(sys.argv[1])]
assert len({e['operation_id'] for e in events}) == 1
assert events[0]['phase']=='start' and events[-1]['phase']=='exit' and events[-1]['exit_code']==0
assert all(e['operation']=='deploy' for e in events)
assert [e['step'] for e in events if e['phase']=='step_started']==[e['step'] for e in events if e['phase']=='step_finished']
PY
echo 'PASS ordinary deployment consumes artifacts without generation, fetch or admission'
: > "$CALL_LOG"
rc=0
FAIL_UPGRADE=1 bash "$work/deploy.sh" as-is > "$work/output" 2>&1 || rc=$?
test "$rc" = 92
test "$(tail -1 "$CALL_LOG")" = 'laplace deploy --configure-server-cache'
python3 - "$ROOT/installation/hart-server-modular.json" "$work" <<'PY'
import json,pathlib,socket,sys
root=pathlib.Path(sys.argv[2]); config=json.load(open(sys.argv[1]))
config.update(host=socket.gethostname().lower(), database='fixture', pgbin=str(root/'bin'),
              installed_config=str(root/'installation/selected.json'))
(root/'installation/selected.json').write_text(json.dumps(config))
PY
: > "$CALL_LOG"
FIXTURE_MANIFEST="$work/installation/selected.json" ALLOW_GRANTS=1 bash "$work/deploy.sh" as-is > "$work/output" 2>&1 || { cat "$work/output"; exit 1; }
sed -e 's/laplace deploy --configure-server-cache/laplace deploy --prepare/' -e 's/^laplace status$/modular grants/' "$work/expected" > "$work/expected-modular"
diff -u "$work/expected-modular" "$CALL_LOG"
grep -q 'modular activation and compatibility readback are required next' "$work/output"
echo 'PASS modular infrastructure preserves cache bindings and defers comparison until owner activation'
schema="$work/src/Laplace/db/schema"
installed="$work/installed/app/migrations/db/schema"
mkdir -p "$schema"
printf 'SELECT 1;\n' > "$schema/10_substrate.sql"
printf 'SELECT 2;\n' > "$schema/20_substrate_grants.sql"
: > "$CALL_LOG"
bash "$work/deploy.sh" as-is > "$work/output" 2>&1 || { cat "$work/output"; exit 1; }
sed '/^laplace status$/i substrate schema and grants' "$work/expected" > "$work/expected-product"
diff -u "$work/expected-product" "$CALL_LOG"
mkdir -p "$installed"
cp "$schema/10_substrate.sql" "$installed/"
: > "$CALL_LOG"
if bash "$work/deploy.sh" drop as-is > "$work/output" 2>&1; then echo 'accepted incomplete installed schema'; exit 1; fi
grep -q 'Missing substrate SQL.*20_substrate_grants.sql' "$work/output"
test ! -s "$CALL_LOG"
cp "$schema/20_substrate_grants.sql" "$installed/"
echo 'PASS the selected application schema and grants are atomic, with incomplete releases rejected before drop'
# A failed nested step must preserve both its own exit and diagnostics.
printf '%s\n' '#!/bin/sh' 'echo "fixture-private-diagnostic" >&2' 'exit 37' > "$work/build.sh"
: > "$work/events"
rc=0
bash "$work/deploy.sh" as-is > "$work/output" 2> "$work/errors" || rc=$?
test "$rc" = 37
grep -q fixture-private-diagnostic "$work/errors"
! grep -q fixture-private-diagnostic "$work/events"
tail -1 "$work/events" | grep -q '"phase":"exit","step":"build","exit_code":37'
echo 'PASS failed deployment preserves exit and private stderr without copying diagnostics to the journal'
for artifact in "${artifacts[@]}"; do
  mv "$work/$artifact" "$work/held"
  : > "$CALL_LOG"
  if bash "$work/deploy.sh" drop as-is > "$work/output" 2>&1; then echo "accepted missing $artifact"; exit 1; fi
  [[ ! -s "$CALL_LOG" ]]
  grep -Eq 'missing deployment artifact' "$work/output"
  mv "$work/held" "$work/$artifact"
  echo "PASS missing $artifact blocks changes before explicit drop"
done
