#!/usr/bin/env bash
# Verify the host-local application database credential against PostgreSQL and synchronize consumer .pgpass files.
# Never modifies database passwords.
# appdb-sync.sh HOST CONNECT_HOST PRIMARY_PGPASS [CONSUMER_PGPASS ...]
set -euo pipefail
set +x
umask 077
[[ $# -ge 3 ]] || { echo 'appdb-sync.sh HOST CONNECT_HOST PRIMARY_PGPASS [CONSUMER_PGPASS ...]' >&2; exit 2; }
host=$1 connect_host=$2; shift 2
primary=$1
[[ $host =~ ^[A-Za-z0-9._-]+$ && $connect_host =~ ^[A-Za-z0-9._-]+$ ]] || { echo 'Invalid host declaration' >&2; exit 2; }

machine_file=${LAPLACE_MACHINE_ENV:-/etc/laplace/machine.env}
database=${LAPLACE_APP_DBNAME:-}
port=${LAPLACE_APP_PGPORT:-${LAPLACE_PGPORT:-}}
role=${LAPLACE_APP_ROLE:-${LAPLACE_ROLE:-}}

if [[ -e $machine_file || -L $machine_file ]]; then
  [[ -f $machine_file && ! -L $machine_file ]] || { echo "Machine declaration must be a regular file: $machine_file" >&2; exit 1; }
  if [[ $(id -u) == 0 ]]; then
    [[ $(stat -c %u "$machine_file") == 0 ]] || { echo "Machine declaration must be root-owned: $machine_file" >&2; exit 1; }
    mode_oct=$(stat -c %a "$machine_file")
    (( (8#$mode_oct & 8#022) == 0 )) || { echo "Machine declaration must not be writable by other users: $machine_file" >&2; exit 1; }
  fi
  while IFS= read -r raw || [[ -n $raw ]]; do
    line=${raw%%$'\r'}
    line=${line#"${line%%[![:space:]]*}"}
    [[ -n $line && $line != \#* && $line == *=* ]] || continue
    line=${line#export }
    key=${line%%=*}
    val=${line#*=}
    key=${key%"${key##*[![:space:]]}"}
    val=${val#"${val%%[![:space:]]*}"}
    val=${val%"${val##*[![:space:]]}"}
    if [[ $val == \'*\' && ${#val} -ge 2 ]]; then val=${val:1:${#val}-2}
    elif [[ $val == \"*\" && ${#val} -ge 2 ]]; then val=${val:1:${#val}-2}; fi
    case $key in
      LAPLACE_APP_DBNAME) [[ -n $database ]] || database=$val ;;
      LAPLACE_APP_PGPORT) [[ -n $port ]] || port=$val ;;
      LAPLACE_PGPORT) [[ -n $port ]] || port=$val ;;
      LAPLACE_APP_ROLE) [[ -n $role ]] || role=$val ;;
      LAPLACE_ROLE) [[ -n $role ]] || role=$val ;;
    esac
  done < "$machine_file"
fi

database=${database:-laplace-app}
port=${port:-5432}
role=${role:-laplace}
[[ $port =~ ^[0-9]+$ && $port -ge 1 && $port -le 65535 ]] || { echo 'Invalid application database port' >&2; exit 1; }
[[ $database =~ ^[A-Za-z0-9_-]+$ && $role =~ ^[A-Za-z0-9_-]+$ ]] || { echo 'Invalid application database or role declaration' >&2; exit 1; }

[[ -f $primary && ! -L $primary && -r $primary && -s $primary ]] || { echo "Primary host-local credential file missing or unreadable: $primary" >&2; exit 1; }
primary_mode=$(stat -c %a "$primary")
[[ $primary_mode == 600 || $primary_mode == 400 ]] || { echo "Primary credential file must be mode 600 or 400: $primary" >&2; exit 1; }

# Parse unescaped pgpass fields (host:port:database:role:password) without exposing secrets on argv.
parse_pgpass_password() {
  local file=$1 want_h=$2 want_p=$3 want_d=$4 want_r=$5
  local raw idx len ch esc field_idx cur f0 f1 f2 f3 f4 found=''
  while IFS= read -r raw || [[ -n $raw ]]; do
    raw=${raw%$'\r'}
    [[ -n $raw && $raw != \#* ]] || continue
    len=${#raw}
    idx=0; esc=0; field_idx=0; cur=''
    f0=''; f1=''; f2=''; f3=''; f4=''
    while (( idx < len )); do
      ch=${raw:idx:1}
      if (( esc )); then
        cur+=$ch
        esc=0
      elif [[ $ch == '\' ]]; then
        esc=1
      elif [[ $ch == ':' && field_idx -lt 4 ]]; then
        case $field_idx in
          0) f0=$cur ;;
          1) f1=$cur ;;
          2) f2=$cur ;;
          3) f3=$cur ;;
        esac
        cur=''
        field_idx=$((field_idx + 1))
      else
        cur+=$ch
      fi
      idx=$((idx + 1))
    done
    (( esc )) && cur+='\'
    (( field_idx == 4 )) || continue
    f4=$cur
    [[ $f0 != '*' && $f1 != '*' && $f2 != '*' && $f3 != '*' ]] || continue
    if [[ $f0 == "$want_h" && $f1 == "$want_p" && $f2 == "$want_d" && $f3 == "$want_r" ]]; then
      if [[ -n $found && $found != "$f4" ]]; then
        echo 'Conflicting duplicate entries in primary credential file' >&2
        return 1
      fi
      found=$f4
    fi
  done < "$file"
  [[ -n $found ]] || { echo "No host-local credential for $want_h:$want_p:$want_d:$want_r in $file" >&2; return 1; }
  printf '%s' "$found"
}

password=$(parse_pgpass_password "$primary" "$connect_host" "$port" "$database" "$role")
work=$(mktemp -d "$(dirname "$primary")/.appdb-sync.XXXXXX")
cleanup() {
  rm -rf "$work"
}
trap cleanup EXIT

PGPASSFILE=/dev/null PGPASSWORD=$password PGCONNECT_TIMEOUT=10 \
  psql -X -w -h "$connect_host" -p "$port" -U "$role" -d "$database" -Atqc 'SELECT 1' > "$work/connection-check"
[[ $(cat "$work/connection-check") == 1 ]] || { echo 'AppDB authentication check failed' >&2; exit 1; }

escaped=${password//\\/\\\\}; escaped=${escaped//:/\\:}
count=0
for destination in "$@"; do
  [[ -f $destination && ! -L $destination ]] || { echo "Existing regular credential file required: $destination" >&2; exit 1; }
  count=$((count+1))
  printf '%s:%s:%s:%s:%s\n' "$connect_host" "$port" "$database" "$role" "$escaped" > "$work/$count"
  awk -F: -v h="$connect_host" -v p="$port" -v d="$database" -v r="$role" \
    '!($1 == h && $2 == p && $3 == d && $4 == r)' "$destination" >> "$work/$count"
done
unset password escaped

count=0
for destination in "$@"; do
  count=$((count+1))
  if cmp -s "$work/$count" "$destination" && [[ $(stat -c %a "$destination") == 600 ]]; then
    continue
  fi
  staged=$(mktemp "$(dirname "$destination")/.pgpass-sync.XXXXXX")
  if ! { cat "$work/$count" > "$staged" && chmod 600 "$staged" && chown --reference="$destination" "$staged" && mv -f "$staged" "$destination"; }; then
    rm -f "$staged"; exit 1
  fi
done
echo "AppDB credentials verified from host-local store for $count consumer(s); database authentication passed"
