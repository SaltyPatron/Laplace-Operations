#!/usr/bin/env bash
# Link the selected Native package and its own static dependencies.
set -euo pipefail
root=${LAPLACE_NATIVE:-/repos/work/agents/Laplace/Laplace/Laplace/.ci-dependencies/Laplace-Native}
build=${LAPLACE_SITE_BUILD:-${LAPLACE_BUILD:-/repos/build/agents/Laplace}/Laplace/release}
pkg=$(cat "$build/.native-package")
cmp "$pkg/lib/liblaplace.so" "${LAPLACE_INSTALL_PREFIX:-/opt/laplace}/lib/liblaplace.so"
work=$(mktemp -d)
trap 'rm -f -- "$work/bench" "$work/bench.c"; rmdir "$work"' EXIT
cp "$(dirname "$0")/isa_bench.c" "$work/bench.c"
compiler=/opt/intel/oneapi/compiler/latest/bin/icx
"$compiler" -O2 -march=x86-64-v2 -fp-model=precise -ffp-contract=off -I"$root/src/core" -I"$root/include" \
    "$work/bench.c" "$pkg/lib/liblaplace.a" "$pkg/lib/liblaplace-math.a" "$pkg/lib/libblake3.a" \
    -lm -pthread -ldl -o "$work/bench"
unset LAPLACE_ISA
cpu=$(python3 -c 'import os; print(min(os.sched_getaffinity(0)))')
taskset -c "$cpu" "$work/bench"
