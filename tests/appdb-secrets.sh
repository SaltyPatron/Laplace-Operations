#!/usr/bin/env bash
set -euo pipefail
: "${TMPDIR:?build scratch required}"
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d "$TMPDIR/appdb-secrets.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir "$work/bin"
export FIXTURE=$work
cat > "$work/machine.env" <<'ENV'
LAPLACE_APP_DBNAME=laplace-app
LAPLACE_APP_PGPORT=5432
LAPLACE_APP_ROLE=laplace
ENV
printf '127.0.0.1:5432:laplace-app:laplace:s\\:ec\\\\ret\nsubstrate:5432:*:laplace:keep-this\n' > "$work/primary.pgpass"
chmod 600 "$work/primary.pgpass"
printf 'other:5432:*:laplace:keep-other\n' > "$work/consumer.pgpass"
chmod 600 "$work/consumer.pgpass"
cat > "$work/bin/psql" <<'PSQL'
#!/usr/bin/env bash
[[ ${FAIL_AT:-} != database ]] || exit 2
[[ ${PGPASSFILE:-} == /dev/null ]] || exit 4
[[ ${PGPASSWORD:-} == 's:ec\ret' ]] || exit 3
echo 1
PSQL
chmod +x "$work/bin/"*
export PATH=$work/bin:$PATH LAPLACE_MACHINE_ENV=$work/machine.env
run(){ bash "$root/secrets/appdb-sync.sh" hart-prod 127.0.0.1 "$work/primary.pgpass" "$work/consumer.pgpass" > "$work/log" 2>&1; }
run
[[ $(stat -c %a "$work/consumer.pgpass") == 600 ]]
grep -Fxq '127.0.0.1:5432:laplace-app:laplace:s\:ec\\ret' "$work/consumer.pgpass"
grep -Fxq 'other:5432:*:laplace:keep-other' "$work/consumer.pgpass"
grep -Fxq 'substrate:5432:*:laplace:keep-this' "$work/primary.pgpass"
before_sha=$(sha256sum "$work/consumer.pgpass")
before_ino=$(stat -c %i "$work/consumer.pgpass")
run
[[ $(sha256sum "$work/consumer.pgpass") == "$before_sha" ]]
[[ $(stat -c %i "$work/consumer.pgpass") == "$before_ino" ]]

export FAIL_AT=database
if run; then echo 'accepted database failure'; exit 1; fi
[[ $(sha256sum "$work/consumer.pgpass") == "$before_sha" ]]
unset FAIL_AT

chmod 644 "$work/primary.pgpass"
if run; then echo 'accepted world-readable primary pgpass'; exit 1; fi
chmod 600 "$work/primary.pgpass"

printf 'substrate:5432:*:laplace:keep-this\n' > "$work/empty.pgpass"
chmod 600 "$work/empty.pgpass"
if bash "$root/secrets/appdb-sync.sh" hart-prod 127.0.0.1 "$work/empty.pgpass" "$work/consumer.pgpass" > "$work/log" 2>&1; then
  echo 'accepted missing appdb entry'
  exit 1
fi
[[ $(sha256sum "$work/consumer.pgpass") == "$before_sha" ]]

ln -s "$work/primary.pgpass" "$work/link.pgpass"
if bash "$root/secrets/appdb-sync.sh" hart-prod 127.0.0.1 "$work/link.pgpass" "$work/consumer.pgpass" > "$work/log" 2>&1; then
  echo 'accepted symlink primary pgpass'
  exit 1
fi
! grep -Eq 's:ec' "$work/log"
[[ -z $(find "$work" -maxdepth 1 -name '.appdb-sync.*' -print) ]]
echo 'PASS host-local appdb auth before sync, escaping, retained entries, idempotence, and failure refusal'
