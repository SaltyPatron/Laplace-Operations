#!/bin/bash
# The data sets the recipes read, as data.tsv declares them (set, kind, origin, into): fetched into $LAPLACE_DATA from
# each publisher at the latest, at the machine's own network speed, so a new host has the Unicode data, ISO 639 and
# the wordnet in minutes instead of receiving a copy of another machine's directory. Nothing here is renamed or
# rewritten: a file lands as the publisher serves it, at the path the recipe reads it from.
#
#   ./data.sh fetch [SET...]    every declared set (or these): mirrored, downloaded when newer, cloned at a pinned commit or the
#                               latest, the latest release, an archive opened, a dump taken once and then kept; a held set
#                               only said to be here or not
#   ./data.sh ensure [SRC...]   idempotently fetch any missing non-held data sets needed by the named recipes (or all)
#   ./data.sh status            each declared set present or missing, then each recipe's roots: resolved or not;
#                               exit 1 when a declared set is missing
#   ./data.sh record            set, file, bytes, SHA-256 of what $LAPLACE_DATA holds for the declared sets
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/laplace.env"
op=${1:-status}; shift || true; manifest=$here/data.tsv
recipes=${LAPLACE_RECIPES:-}
if [ -z "$recipes" ] || [ ! -d "$recipes" ]; then
  if [ -n "${LAPLACE_INSTALL_PREFIX:-}" ] && [ -d "$LAPLACE_INSTALL_PREFIX/share/laplace/recipes" ]; then
    recipes=$LAPLACE_INSTALL_PREFIX/share/laplace/recipes
  else
    recipes=$LAPLACE_SRC/Laplace-Engine/recipes
  fi
fi
resolve_python(){
  local cand out
  for cand in "${LAPLACE_PYTHON:-}" python3 python; do
    [ -n "$cand" ] || continue
    if "$cand" -c 'import sys' >/dev/null 2>&1; then
      printf '%s' "$cand"
      return 0
    fi
  done
  if command -v py >/dev/null 2>&1; then
    out=$(py -3 -c 'import sys; print(sys.executable)' 2>/dev/null | tr -d '\r' || true)
    if [ -n "$out" ] && "$out" -c 'import sys' >/dev/null 2>&1; then
      printf '%s' "$out"
      return 0
    fi
  fi
  if command -v uv >/dev/null 2>&1; then
    out=$(uv python find --offline 2>/dev/null | head -1 | tr -d '\r' || true)
    if [ -n "$out" ] && "$out" -c 'import sys' >/dev/null 2>&1; then
      printf '%s' "$out"
      return 0
    fi
  fi
  printf '%s' "${LAPLACE_PYTHON:-python3}"
}
PYTHON=$(resolve_python)
rows(){ grep -v '^#' "$manifest" | grep .; }
sets(){ rows | cut -f1 | sed 's/-{edition}$/-*/' | sort -u; }                   # a release set's directory carries its edition
set_dir_glob(){ local s=$1 into
  into=$(rows | awk -F '\t' -v s="$s" '$1 == s && $2 == "wikidata-cartridge" { print $4; exit }')
  if [ -n "$into" ]; then printf '%s/Wikidata/%s' "$LAPLACE_DATA" "$into"
  else printf '%s/%s' "$LAPLACE_DATA" "$s"; fi
}
get(){ curl -fsSL --retry 3 -R --create-dirs -o "$2" ${3:+-z "$3"} "$1"; }     # -R: the publisher's time; -z: only when newer
urls(){ "$PYTHON" -c '
import json,sys
key=sys.argv[1]
rows=json.load(sys.stdin)
if key=="browser_download_url": rows=rows["assets"]
for row in rows:
    url=row.get(key)
    if url and url.startswith("https://") and not any(c.isspace() for c in url): print(url)
' "$1"; }
landed(){ local set=$1; shift; mkdir -p "$LAPLACE_DATA/$set"; { [ ! -f "$LAPLACE_DATA/$set/.landed" ] || cat "$LAPLACE_DATA/$set/.landed"; printf '%s\n' "$@"; } | grep . | sort -u > "$LAPLACE_DATA/$set/.landed.new"; mv -f "$LAPLACE_DATA/$set/.landed.new" "$LAPLACE_DATA/$set/.landed"; }
top(){ local p=${1#./}; p=${p%%/*}; printf '%s' "$p"; }                          # the first component of a path under the set
land(){ local set=$1 into=$2 name=$3; case $into in */) echo "$LAPLACE_DATA/$set/${into#./}$name" ;; .) echo "$LAPLACE_DATA/$set" ;; *) echo "$LAPLACE_DATA/$set/$into" ;; esac; }
verify_input(){
  local set=$1 name=$2 f=$3 dataset path bytes checksum digest
  if [ -f "$here/archive-checks.tsv" ]; then
    while IFS=$'\t' read -r dataset path bytes checksum; do
      [[ "$dataset" == "$set" && "$path" == "$name" ]] || continue
      case $checksum in
        sha256:*) digest=$(sha256sum < "$f") ;;
        md5:*) digest=$(md5sum < "$f") ;;
        *) echo "Unknown publisher checksum for $name" >&2; return 1 ;;
      esac
      [[ $(stat -c %s "$f") == "$bytes" && ${digest%% *} == "${checksum#*:}" ]] ||
        { echo "Publisher archive mismatch: $name" >&2; return 1; }
    done < "$here/archive-checks.tsv"
  fi
}
fetch_row(){ local set=$1 kind=$2 origin=$3 into=$4 dest
  case $kind in
    alpoge)
            "$PYTHON" "$here/corpora/alpoge.py" --root "$LAPLACE_DATA" || return 1
            test -s "$LAPLACE_DATA/$set/$into/verification/SHA256SUMS.sources" || return 1
            landed "$set" "$into" "$into-original-parts" ;;
    erh)
            "$PYTHON" "$here/corpora/riemann.py" --root "$LAPLACE_DATA" || return 1
            test -s "$LAPLACE_DATA/$set/$into/verification/sources.tsv" || return 1
            landed "$set" "$into" ;;
    openmath)
            "$PYTHON" "$here/corpora/openmath.py" "$LAPLACE_DATA/$set" --fetch --dictionaries-only || return 1
            landed "$set" "$into" projection NOTICE.txt sources.json ;;
    unicode-math)
            "$PYTHON" "$here/corpora/unicode_math.py" "$LAPLACE_DATA/$set" --fetch || return 1
            landed "$set" originals projection NOTICE.txt sources.json ;;
    wikidata-cartridge)
            "$PYTHON" "$here/corpora/wikidata_cartridge.py" "$LAPLACE_DATA/Wikidata/$into" --cartridge "$origin" --fetch || return 1
            landed Wikidata cartridges ;;
    metamath)
            "$PYTHON" "$here/corpora/metamath.py" "$LAPLACE_DATA/$set" --fetch || return 1
            landed "$set" originals projection NOTICE.txt sources.json ;;
    oeis)
            "$PYTHON" "$here/corpora/oeis.py" "$LAPLACE_DATA/$set" --fetch || return 1
            landed "$set" originals projection NOTICE.txt sources.json ;;
    mathlib4)
            "$PYTHON" "$here/corpora/mathlib4.py" "$LAPLACE_DATA/$set" --fetch || return 1
            landed "$set" repo projection sources.json ;;
    the-algorithms)
            "$PYTHON" "$here/corpora/the_algorithms.py" "$LAPLACE_DATA/$set" --fetch || return 1
            landed "$set" python c projection sources.json ;;
    notation)
            mkdir -p "$LAPLACE_DATA/$set"
            dest="$LAPLACE_DATA/$set/$into"
            if ! cmp -s "$here/$origin" "$dest"; then
              cp "$here/$origin" "$dest.partial" && mv -f "$dest.partial" "$dest" || return 1
            fi
            landed "$set" "$into" ;;
    gutenberg)
            "$PYTHON" "$here/acceptance/gutenberg.py" "$LAPLACE_DATA/$set/$into" --fetch "$origin" || return 1
            landed "$set" "$into" ;;
    file)   dest=$(land "$set" "$into" "${origin##*/}"); get "$origin" "$dest" "$([ -f "$dest" ] && echo "$dest")" || return 1
            verify_input "$set" "${dest#"$LAPLACE_DATA/$set/"}" "$dest" || return 1
            landed "$set" "$(top "${dest#"$LAPLACE_DATA/$set/"}")"
            printf '  %-28s %s\n' "$set" "${dest#"$LAPLACE_DATA"/}" ;;
    once)   # a publisher that keeps only its current file (a dump replaced in place): a host that holds one already keeps it, so what
            # staging loaded stays what staging holds; a host with none takes the current one. into is the pattern of what counts.
            local have; have=$(ls -d "$LAPLACE_DATA/$set"/$into 2>/dev/null | head -1 || true)
            if [ -n "$have" ]; then printf '  %-28s %s held: not fetched again\n' "$set" "${have#"$LAPLACE_DATA/$set/"}"; landed "$set" "$(top "${have#"$LAPLACE_DATA/$set/"}")"
            else local name=${origin##*/}; mkdir -p "$LAPLACE_DATA/$set"
              case $name in
                *.tar.gz|*.tgz|*.tar.bz2|*.tar.xz|*.zip)                                   # an archive: kept under .archive, opened into the set
                  f=$LAPLACE_DATA/$set/.archive/$name; get "$origin" "$f" || return 1
                  case $f in *.tar.gz|*.tgz|*.tar.bz2|*.tar.xz) tar --force-local -xf "$f" -C "$LAPLACE_DATA/$set"; members=$(tar --force-local -tf "$f") ;;
                             *.zip) unzip -q -o -DD "$f" -d "$LAPLACE_DATA/$set"; members=$(unzip -Z1 "$f") ;; esac
                  landed "$set" $(printf '%s\n' "$members" | sed 's|^\./||; s|/.*||' | sort -u) ;;
                *) get "$origin" "$LAPLACE_DATA/$set/$name" || return 1; landed "$set" "$name" ;;
              esac
              printf '  %-28s %s, the publisher'"'"'s current file\n' "$set" "$name"; fi ;;
    listing) local u listing; listing=$(curl -fsSL --retry 3 "$origin" | urls download_url)
            [[ -n "$listing" ]] || { echo "No files in $origin" >&2; return 1; }
            for u in $listing; do
              dest=$(land "$set" "$into" "${u##*/}"); get "$u" "$dest" "$([ -f "$dest" ] && echo "$dest")"; done; landed "$set" "$(top "$into")"
            printf '  %-28s %s: %s files from %s\n' "$set" "${into%/}" "$(ls "$LAPLACE_DATA/$set/${into%/}" | wc -l)" "$origin" ;;
    release) local u name edition pre=${into%%\**}
            u=$(curl -fsSL --retry 3 "$origin" | urls browser_download_url | while read -r x; do case ${x##*/} in $into) echo "$x" ;; esac; done)
            [[ "$u" != *$'\n'* ]] || { echo "Ambiguous release asset $into" >&2; return 1; }
            [ -n "$u" ] || { echo "  $set: no asset of the latest release matches $into"; return 1; }
            name=${u##*/}; edition=${name#"$pre"}; edition=${edition%%.*}; set=${set//\{edition\}/$edition}   # the name after the pattern's prefix, before its extension
            dest=$LAPLACE_DATA/$set/$name; get "$u" "$dest" "$([ -f "$dest" ] && echo "$dest")"; landed "$set" "$name"
            printf '  %-28s %s, the latest release\n' "$set" "$name" ;;
    git)    local pin=""; case $into in *@*) pin=${into##*@}; into=${into%@*} ;; esac; dest=$LAPLACE_DATA/$set/${into%/}
            if [ -n "$pin" ]; then                                              # the declared commit, and no other
              [ -d "$dest/.git" ] || { mkdir -p "$(dirname "$dest")"; git init -q "$dest"; git -C "$dest" remote add origin "$origin"; }
              [ "$(git -C "$dest" rev-parse HEAD 2>/dev/null)" = "$pin" ] || { git -C "$dest" fetch -q --depth 1 origin "$pin" && git -C "$dest" -c advice.detachedHead=false checkout -q --force "$pin"; }
            elif [ -d "$dest/.git" ]; then git -C "$dest" pull -q --ff-only 2>/dev/null || { git -C "$dest" fetch -q --depth 1 origin && git -C "$dest" reset -q --hard FETCH_HEAD; }
            else mkdir -p "$(dirname "$dest")"; git clone -q --depth 1 "$origin" "$dest"; fi
            if [ "${into%/}" = . ]; then landed "$set" '*'; else landed "$set" "$(top "$into")"; fi
            printf '  %-28s %s at %s%s\n' "$set" "${into%/}" "$(git -C "$dest" rev-parse --short HEAD)" "${pin:+ (pinned)}" ;;
    archive) dest=$LAPLACE_DATA/$set; mkdir -p "$dest"; local name=${origin##*/}
            case $into in *.tgz|*.tar.gz|*.tar.bz2|*.tar.xz|*.zip) name=${into##*/}; into=${into%/*}; [ "$into" != "$name" ] || into=. ;; esac   # a URL that does not name its file: into names it
            [ "$into" = . ] || { dest=$dest/${into%/}; mkdir -p "$dest"; }
            f=$LAPLACE_DATA/$set/.archive/$name
            get "$origin" "$f" "$([ -f "$f" ] && echo "$f")"
            verify_input "$set" "$name" "$f" || return 1
            case $f in *.tar.gz|*.tgz|*.tar.bz2|*.tar.xz) tar --force-local -xf "$f" -C "$dest"; members=$(tar --force-local -tf "$f") ;;
                       *.zip) unzip -q -o -DD "$f" -d "$dest"; members=$(unzip -Z1 "$f") ;; *) echo "  $set: $f is not an archive data.sh opens"; return 1 ;; esac
            if [ "$into" = . ]; then landed "$set" $(printf '%s\n' "$members" | sed 's|^\./||; s|/.*||' | sort -u); else landed "$set" "$(top "$into")"; fi
            printf '  %-28s %s opened\n' "$set" "$name" ;;
    extract) dest=$LAPLACE_DATA/$set/${into%/}; mkdir -p "$dest"
            "$PYTHON" -m zipfile -e "$LAPLACE_DATA/$set/$origin" "$dest"          # the publisher's archive, opened beside itself
            landed "$set" "$(top "$into")"
            printf '  %-28s %s opened into %s\n' "$set" "${origin##*/}" "${into%/}" ;;
    held)   # declared, not fetched: what it came from is recorded; whether it is here is said, and nothing is brought
            local have; have=$(ls -d "$LAPLACE_DATA/$set"/$into 2>/dev/null | head -1 || true)
            if [ -n "$have" ]; then landed "$set" $(for h in "$LAPLACE_DATA/$set"/$into; do [ -e "$h" ] && top "${h#"$LAPLACE_DATA/$set/"}" && echo; done); printf '  %-28s %s held (from %s): not fetched\n' "$set" "${into%/}" "$origin"
            else printf '  %-28s %s is not here, and data.sh does not fetch it (from %s; Laplace-Operations#6)\n' "$set" "${into%/}" "$origin"; return 1; fi ;;
    *) echo "  $set: $kind is not a kind data.sh fetches"; return 1 ;;
  esac; }
case $op in
  fetch)
    mkdir -p "$LAPLACE_DATA"
    # Validate the full selection before doing any I/O. A conditional function call
    # suppresses errexit throughout its body, including failed git and unzip commands.
    for requested in "$@"; do
      rows | cut -f1 | sed 's/-{edition}$//' | grep -Fx -- "${requested%-\{edition\}}" >/dev/null ||
        { echo "Unknown data set: $requested" >&2; exit 2; }
    done
    count=0 failed=0
    while IFS=$'\t' read -r set kind origin into; do
      if (( $# )); then
        selected=0
        for requested in "$@"; do
          if [[ "${requested%-\{edition\}}" == "${set%-\{edition\}}" ]]; then selected=1; fi
        done
        ((selected)) || continue
      fi
      # Let unrelated declarations finish. Each row must run with its own
      # errexit, even when the parent needs its exit status.
      set +e
      ( set -e; fetch_row "$set" "$kind" "$origin" "$into" )
      status=$?
      set -e
      if ((status)); then
        printf 'data: failed %s %s (%d)\n' "$set" "$into" "$status" >&2
        failed=$((failed+1))
      else
        count=$((count+1))
      fi
    done < <(rows)
    echo "data: $count declarations completed, $failed failed under $LAPLACE_DATA"
    (( count > 0 && failed == 0 )) ;;
  ensure)
    mkdir -p "$LAPLACE_DATA"
    [ -d "$recipes" ] || { echo "data: recipes directory not found: $recipes" >&2; exit 2; }
    missing_raw=$("$PYTHON" - "$manifest" "$recipes" "$LAPLACE_DATA" "${LAPLACE_SOURCES:-}" "${LAPLACE_ENSURE_KNOWN_ONLY:-0}" "$@" <<'PY'
import fnmatch, os, pathlib, sys
manifest_path, recipes_dir, data_dir, default_sources, known_only = sys.argv[1:6]
requested = [a for a in sys.argv[6:] if a and not a.startswith("-")]
rows = [line.split("\t") for line in pathlib.Path(manifest_path).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")]
# Parse recipe sources, aliases, after dependencies, and $LAPLACE_DATA roots/files.
rec_root = pathlib.Path(recipes_dir)
sources = {}
aliases = {}
for src_file in sorted(rec_root.glob("*/source")):
    name = src_file.parent.name
    after, paths = [], []
    for raw in src_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"): continue
        parts = line.split()
        k = parts[0]
        if k == "name" and len(parts) > 1: name = parts[1]
        elif k == "alias":
            for a in parts[1:]: aliases[a] = name
        elif k == "after": after.extend(parts[1:])
        elif k in ("root", "file") and len(parts) > 1: paths.append(parts[1])
    sources[name] = (after, paths)
    aliases[name] = name
if not requested:
    if default_sources.strip():
        requested = default_sources.split()
    else:
        order_file = rec_root / "order"
        if order_file.is_file():
            requested = [l.strip() for l in order_file.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
        else:
            requested = sorted(sources)
# Expand selected sources + transitive `after` dependencies.
selected = []
seen = set()
def visit(tok):
    canon = aliases.get(tok)
    if canon is None:
        if known_only == "1":
            return
        sys.stderr.write(f"Unknown source: {tok}\n")
        sys.exit(2)
    if canon in seen: return
    seen.add(canon)
    for dep in sources[canon][0]:
        if dep in aliases: visit(dep)
    selected.append(canon)
for tok in requested:
    visit(tok)
# Match each source's $LAPLACE_DATA/... patterns against non-held data.tsv sets.
needed_sets = []
seen_sets = set()
for src in selected:
    for p in sources[src][1]:
        if not p.startswith("$LAPLACE_DATA/"): continue
        rel = p[len("$LAPLACE_DATA/"):].strip("/")
        top = rel.split("/")[0]
        for row in rows:
            ds, kind, origin, into = row[:4]
            if kind in ("held", "extract"): continue
            matched = False
            if kind == "wikidata-cartridge":
                target_rel = f"Wikidata/{into}".strip("/")
                matched = rel == target_rel or rel.startswith(target_rel + "/") or fnmatch.fnmatchcase(target_rel, rel)
            else:
                pat = ds.replace("{edition}", "*")
                matched = (rel == ds or rel.startswith(ds + "/") or top == ds
                           or fnmatch.fnmatchcase(top, pat) or fnmatch.fnmatchcase(pat, top))
            if matched:
                canon_set = ds.removesuffix("-{edition}")
                if canon_set not in seen_sets:
                    seen_sets.add(canon_set)
                    needed_sets.append((canon_set, ds, kind, into))
# Filter to sets missing on disk under LAPLACE_DATA.
data_root = pathlib.Path(data_dir)
missing = []
for canon_set, ds, kind, into in needed_sets:
    if kind == "wikidata-cartridge":
        dirs = [data_root / "Wikidata" / into]
    elif "{edition}" in ds:
        dirs = [d for d in data_root.glob(ds.replace("{edition}", "*")) if d.is_dir()]
    else:
        dirs = [data_root / ds]
    present = any(d.is_dir() and any(f.is_file() and f.name != ".landed" for f in d.rglob("*")) for d in dirs)
    if not present:
        missing.append(canon_set)
for m in missing:
    print(m)
PY
    )
    missing=()
    while IFS= read -r line; do
      [ -n "$line" ] && missing+=("$line")
    done <<< "$missing_raw"
    if [ "${#missing[@]}" -eq 0 ]; then
      [ "${LAPLACE_ENSURE_KNOWN_ONLY:-0}" = 1 ] || echo "data: all declared fetchable sets present under $LAPLACE_DATA"
      exit 0
    fi
    echo "data: fetching missing declared sets: ${missing[*]}"
    exec bash "$0" fetch "${missing[@]}" ;;
  status)
    bad=0
    for s in $(sets); do
      glob=$(set_dir_glob "$s")
      d=$(ls -d $glob 2>/dev/null | tail -1 || true)
      if [ -n "$d" ] && [ -n "$(ls -A "$d")" ]; then
        label=$s; [[ "$s" == *"*"* ]] && label=${d##*/}
        printf '  %-28s %s files\n' "$label" "$(find "$d" -type f | wc -l)"
        # what the set's directory holds beside what the declarations land there: an older sibling a root pattern may
        # resolve to instead of the declared one; said, never removed (the operator decides what leaves a data directory)
        if [ -f "$d/.landed" ] && ! grep -qx '\*' "$d/.landed"; then
          extra=$({ ls -A "$d" | grep -v '^\.' | grep -vxF -f "$d/.landed" || true; } | tr '\n' ' ')   # nothing extra is the good case, not a failure
          [ -z "$extra" ] || printf '  %-28s also holds: %s\n' "" "$extra"; fi
      else printf '  %-28s missing\n' "$s"; bad=$((bad + 1)); fi
    done
    echo "data: $(sets | wc -l) sets declared, $bad missing, under $LAPLACE_DATA"
    if [ -d "$recipes" ]; then echo "recipes' roots:"
      for src in "$recipes"/*/source; do
        name=$(sed -n 's/^name //p' "$src" | head -1); n=0
        while read -r root; do r=$(set +u; eval echo "$root"); for d in $r; do [ -d "$d" ] && { printf '  %-28s %s\n' "$name" "${d#"$LAPLACE_DATA"/}"; n=1; }; done; done < <(sed -n 's/^root //p' "$src")
        [ "$n" = 1 ] || printf '  %-28s no root present\n' "$name"
      done
    fi; [ "$bad" = 0 ] ;;
  record)
    printf 'set\tfile\tbytes\tsha256\n'
    for s in $(sets); do
      glob=$(set_dir_glob "$s")
      for d in $glob; do [ -d "$d" ] || continue
        find "$d" -type f -printf '%s\t%p\n' | sort -k2 | while IFS=$'\t' read -r bytes f; do printf '%s\t%s\t%s\t%s\n' "$s" "${f#"$d"/}" "$bytes" "$(sha256sum "$f" | cut -c1-64)"; done; done; done ;;
  *) echo "data.sh fetch [SET...]|ensure [SOURCE...]|status|record"; exit 2 ;;
esac
