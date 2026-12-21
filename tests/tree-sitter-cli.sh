#!/usr/bin/env bash
# Exercise the Linux setup dependency against the real CLI and runtime pin.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -r -- "$scratch"' EXIT
tree=${1:-${LAPLACE_DEPSRC:-/repos/src}/tree-sitter}
deps="$scratch/deps"
installer="$here/installation/tree-sitter-cli.sh"
before=$(git -C "$tree" rev-parse HEAD)
program=$(bash "$installer" "$tree" "$deps")
[[ -x $program && $(git -C "$tree" rev-parse HEAD) == "$before" ]]
# A second setup can reuse it offline, before accessing a source or compiler.
[[ $(bash "$installer" "$scratch/no-checkout" "$deps") == "$program" ]]
for build in operator agents/Laplace-Engine agents/Laplace-Operations; do
  env -i HOME="$scratch" PATH=/usr/bin:/bin LAPLACE_DEPS="$deps" LAPLACE_BUILD="$scratch/$build" \
    LAPLACE_PYTHON=/usr/bin/true bash -ec '
      . "$1/laplace.env"
      [[ $LAPLACE_TREESITTER_CLI == "$2" ]]
      "$LAPLACE_TREESITTER_CLI" --version
    ' test "$here" "$program"
done
echo 'PASS pinned Tree-sitter CLI available to operator and clean runner builds'
