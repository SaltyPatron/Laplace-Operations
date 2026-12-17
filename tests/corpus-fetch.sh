#!/usr/bin/env bash
# Exercise the real per-row failure path with local inputs only.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
dir=$(mktemp -d)
file_url_prefix="file://"
if command -v cygpath >/dev/null 2>&1; then dir=$(cygpath -m "$dir"); file_url_prefix="file:///"; fi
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
tar --force-local -cJf "$dir/words.tar.xz" -C "$dir/input" omw
printf 'Lexicon\tarchive\t%s%s/words.tar.xz\twords.tar.xz\n' "$file_url_prefix" "$dir" > "$dir/data.tsv"
printf 'Lexicon\twords.tar.xz\t%s\tsha256:bad\n' "$(stat -c %s "$dir/words.tar.xz")" > "$dir/archive-checks.tsv"
if bash "$dir/data.sh" fetch Lexicon 2>"$dir/error"; then exit 1; fi
grep -q 'Publisher archive mismatch' "$dir/error"
test ! -e "$dir/data/Lexicon/omw/test.xml"
sed -i "s/:bad/:$(sha256sum < "$dir/words.tar.xz" | cut -d' ' -f1)/" "$dir/archive-checks.tsv"
bash "$dir/data.sh" fetch Lexicon
cmp "$dir/input/omw/test.xml" "$dir/data/Lexicon/omw/test.xml"
# data.sh status resolves wikidata-cartridge under Wikidata/<into>, and data.sh ensure
# fetches only missing non-held sets while skipping already-staged and held sets.
mkdir -p "$dir/recipes/lex" "$dir/recipes/wd-math" "$dir/recipes/private" "$dir/corpora"
printf 'name lex\nroot $LAPLACE_DATA/Lexicon\n' > "$dir/recipes/lex/source"
printf 'name wd-math\nafter lex\nroot $LAPLACE_DATA/Wikidata/cartridges/mathematics\n' > "$dir/recipes/wd-math/source"
printf 'name private\nroot $LAPLACE_DATA/Private\n' > "$dir/recipes/private/source"
printf 'lex\nwd-math\nprivate\n' > "$dir/recipes/order"
printf 'symbol\tlatex\npi\t\\pi\n' > "$dir/corpora/notation.tsv"
mkdir -p "$dir/data/Wikidata/cartridges/mathematics" "$dir/recipes/latex-note"
printf 'ok\n' > "$dir/data/Wikidata/cartridges/mathematics/triples.tsv"
printf 'name latex-note\nroot $LAPLACE_DATA/LaTeX-Math\n' > "$dir/recipes/latex-note/source"
printf 'Lexicon\tarchive\t%s%s/words.tar.xz\twords.tar.xz\nWikidata-Math\twikidata-cartridge\tmathematics\tcartridges/mathematics\nLaTeX-Math\tnotation\tcorpora/notation.tsv\tnotation.tsv\nPrivate\theld\tunrecorded\titem\n' "$file_url_prefix" "$dir" > "$dir/data.tsv"
# status reports Wikidata-Math as present (not missing) when Wikidata/cartridges/mathematics has files
status_out=$(LAPLACE_RECIPES="$dir/recipes" bash "$dir/data.sh" status || true)
printf '%s\n' "$status_out" | grep -q 'Wikidata-Math.*1 files'
# ensure skips Lexicon (present) and Private (held), fetches missing LaTeX-Math
LAPLACE_RECIPES="$dir/recipes" bash "$dir/data.sh" ensure lex private latex-note
cmp "$dir/corpora/notation.tsv" "$dir/data/LaTeX-Math/notation.tsv"
# second ensure is a zero-work no-op
ensure_again=$(LAPLACE_RECIPES="$dir/recipes" bash "$dir/data.sh" ensure lex private latex-note)
printf '%s\n' "$ensure_again" | grep -q 'all declared fetchable sets present'
# unknown source fails loudly
if LAPLACE_RECIPES="$dir/recipes" bash "$dir/data.sh" ensure nonexistent-source 2>/dev/null; then exit 1; fi
# ingest.sh ensure_sources_data skips flags/paths/LAPLACE_SKIP_DATA_ENSURE and fetches missing source sets
eval "$(sed -n '/^ensure_sources_data(){/,/^}/p' "$root/ingest.sh")"
here=$dir
rm -rf "$dir/data/LaTeX-Math"
LAPLACE_RECIPES="$dir/recipes" ensure_sources_data --plan latex-note
test ! -f "$dir/data/LaTeX-Math/notation.tsv"
LAPLACE_RECIPES="$dir/recipes" ensure_sources_data "$dir/corpora/notation.tsv"
test ! -f "$dir/data/LaTeX-Math/notation.tsv"
LAPLACE_SKIP_DATA_ENSURE=1 LAPLACE_RECIPES="$dir/recipes" ensure_sources_data latex-note
test ! -f "$dir/data/LaTeX-Math/notation.tsv"
LAPLACE_RECIPES="$dir/recipes" ensure_sources_data latex-note
cmp "$dir/corpora/notation.tsv" "$dir/data/LaTeX-Math/notation.tsv"
