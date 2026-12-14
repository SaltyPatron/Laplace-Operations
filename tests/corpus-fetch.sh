#!/usr/bin/env bash
# Exercise the real per-row failure path with local inputs only.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
cp "$root/data.sh" "$dir/"
printf 'LAPLACE_SRC=$PWD\n' > "$dir/laplace.env"
export LAPLACE_DATA="$dir/data"
mkdir -p "$dir/data/Present"
printf 'payload\n' > "$dir/data/Present/item"
printf 'Absent\theld\tunrecorded\titem\nPresent\theld\tunrecorded\titem\n' > "$dir/data.tsv"
if bash "$dir/data.sh" fetch Present Unknown; then exit 1; fi
test ! -f "$dir/data/Present/.landed"
if bash "$dir/data.sh" fetch; then exit 1; fi
grep -qx item "$dir/data/Present/.landed"
bash "$dir/data.sh" fetch Present
printf 'Corrupt\textract\tbad.zip\topen/\n' > "$dir/data.tsv"
mkdir -p "$dir/data/Corrupt"
printf 'invalid\n' > "$dir/data/Corrupt/bad.zip"
if bash "$dir/data.sh" fetch Corrupt 2>"$dir/error"; then exit 1; fi
grep -q 'failed Corrupt' "$dir/error"
test ! -f "$dir/data/Corrupt/.landed"
# A real XZ release must verify before extraction, including after a failed attempt.
mkdir -p "$dir/input/omw"
printf 'lexicon\n' > "$dir/input/omw/test.xml"
tar -cJf "$dir/words.tar.xz" -C "$dir/input" omw
printf 'Lexicon\tarchive\tfile://%s/words.tar.xz\twords.tar.xz\n' "$dir" > "$dir/data.tsv"
printf 'Lexicon\twords.tar.xz\t%s\tsha256:bad\n' "$(stat -c %s "$dir/words.tar.xz")" > "$dir/archive-checks.tsv"
if bash "$dir/data.sh" fetch Lexicon 2>"$dir/error"; then exit 1; fi
grep -q 'Publisher archive mismatch' "$dir/error"
test ! -e "$dir/data/Lexicon/omw/test.xml"
sed -i "s/:bad/:$(sha256sum < "$dir/words.tar.xz" | cut -d' ' -f1)/" "$dir/archive-checks.tsv"
bash "$dir/data.sh" fetch Lexicon
cmp "$dir/input/omw/test.xml" "$dir/data/Lexicon/omw/test.xml"
