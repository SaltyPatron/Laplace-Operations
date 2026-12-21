#!/usr/bin/env bash
# Linux setup builds the generator once as the operator. Runner build trees
# are disposable. Neither root nor the runner needs a personal Rust install.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
source_tree=${1:?tree-sitter source}
prefix=${2:?dependency prefix}
read -r version revision < <(awk -F '\t' '$1=="tree-sitter-cli" {print $2, $6}' "$here/dependencies.tsv")
runtime=$(awk -F '\t' '$1=="tree-sitter" {print $6}' "$here/dependencies.tsv")
[[ $revision =~ ^[a-f0-9]{40}$ && $runtime == "$revision" ]] ||
    { echo "Tree-sitter CLI and runtime pins must match" >&2; exit 1; }
expected="tree-sitter ${version%%-*}"
bin="$prefix/tree-sitter-cli/$revision/bin"
program="$bin/tree-sitter"
if [[ -x $program ]] && [[ $("$program" --version) == "$expected" ]]; then
    echo "$program"
    exit 0
fi
mkdir -p "$bin"
scratch=$(mktemp -d "$bin/.build.XXXXXXXX")
trap 'rm -r -- "$scratch"' EXIT
# Leave the operator's checkout and any local edits untouched. A new
# shallow clone may need the specific commit in addition to its branch tip.
if ! git -C "$source_tree" cat-file -e "$revision^{commit}"; then
    git -C "$source_tree" fetch --no-tags --depth=1 origin "$revision"
fi
git -C "$source_tree" archive "$revision" | tar -x -C "$scratch"
cd "$scratch"
export PATH="/usr/lib/rust-1.91/bin:$PATH"
cargo build --locked --release --package tree-sitter-cli --target-dir "$scratch/target"
[[ $(target/release/tree-sitter --version) == "$expected" ]] ||
    { echo "Expected $expected from $revision" >&2; exit 1; }
install -m 755 target/release/tree-sitter "$scratch/tree-sitter"
mv -fT "$scratch/tree-sitter" "$program"
echo "$program"
