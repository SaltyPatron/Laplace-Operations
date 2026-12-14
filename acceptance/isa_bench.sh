#!/usr/bin/env bash
# Link the matching Native package in the ephemeral SSH job. No runtime or database changes.
set -euo pipefail
root=/repos/work/agents/Laplace/Laplace/Laplace/.ci-dependencies/Laplace-Native
pkg=$(cat /repos/build/agents/Laplace/Laplace/release/.native-package)
cmp "$pkg/lib/liblaplace.so" /opt/laplace/lib/liblaplace.so
work=$(mktemp -d)
trap 'rm -f -- "$work/bench" "$work/bench.c"; rmdir "$work"' EXIT
cp "$(dirname "$0")/isa_bench.c" "$work/bench.c"
compiler=/opt/intel/oneapi/compiler/latest/bin/icx
"$compiler" -O2 -march=x86-64-v2 -fp-model=precise -ffp-contract=off -I"$root/src/core" -I"$root/include" \
    "$work/bench.c" "$pkg/lib/liblaplace.a" "$pkg/lib/liblaplace-math.a" -lm -pthread -ldl -o "$work/bench"
unset LAPLACE_ISA
cpu=$(python3 -c 'import os; print(min(os.sched_getaffinity(0)))')
taskset -c "$cpu" "$work/bench"
