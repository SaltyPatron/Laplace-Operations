#!/usr/bin/env bash
# Installed CPU comparison. Both operations avoid PostgreSQL. Read and hash
# the same source files before timing, so cold network/storage is excluded.
set -euo pipefail
[[ $# -ge 3 && $1 =~ ^[1-9][0-9]*$ ]] || { echo 'Expected thread count, dispatch and source files or bench' >&2; exit 2; }
threads=$1
case $2 in native) unset LAPLACE_ISA ;; avx2|scalar|avx512) export LAPLACE_ISA=$2 ;; *) exit 2 ;; esac
shift 2
prefix=${LAPLACE_INSTALL_PREFIX:-/opt/laplace}
share=$prefix/share/laplace
engine=$prefix/bin/laplace
export LAPLACE_TIER0=$share/tier0.bin LAPLACE_HIGHWAY=$share/highway.bin LAPLACE_FLAGS=$share/tier0.flags
export LAPLACE_CHESS=$share/tier0.chess LAPLACE_MANIFEST=$share/manifest LAPLACE_GRAMMARS=$prefix/lib/grammars
export LAPLACE_RECIPES=$share/recipes LAPLACE_DATA=${LAPLACE_DATA:-/vault/Data}
export LD_LIBRARY_PATH=$prefix/lib OMP_NUM_THREADS=$threads
unset LAPLACE_INGEST_PROGRESS_PATH
hostname -s
date -u +%FT%TZ
grep -m1 '^model name' /proc/cpuinfo
echo "release $(cat "$prefix/lib/.laplace-source-revision")"
sha256sum "$engine" "$prefix/lib/liblaplace.so" "$LAPLACE_TIER0" "$LAPLACE_HIGHWAY"
(cd "$LAPLACE_RECIPES" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum)
if [[ $1 == bench && $# == 1 ]]; then exec "$engine" bench; fi
cd "$LAPLACE_DATA"
for input; do
    [[ -f "$input" && $(realpath "$input") == "$LAPLACE_DATA/"* ]]
    sha256sum -- "$input"
done
exec "$engine" ingest --no-load -j "$threads" "$@"
