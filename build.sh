#!/bin/sh
# Build Laplace: Laplace-Native once, installed as the CMake package LaplaceNative (native-package.sh), then the
# extension and the engine against that package.
#   ./build.sh            build both
#   ./build.sh install    also install the extension into PostgreSQL's directories
set -e
stage=
trap '[ -z "$stage" ] || rm -rf -- "$stage"' EXIT
here=$(cd "$(dirname "$0")" && pwd)
. "$here/laplace.env"
if [ "${1:-}" = install ]; then
  . "$here/operation-lock.sh"
  laplace_host_lock exclusive
fi
bash "$LAPLACE_SRC/Laplace-Engine/tools/build_grammars.sh" "$LAPLACE_SRC/Laplace-Engine/recipes/formats/grammars" "$LAPLACE_GRAMMARS"
native=$(bash "$here/native-package.sh" "$LAPLACE_SRC/Laplace-Native")
contract=$(grep '^[a-z]' "$here/toolchain/determinism.tsv")
for r in Laplace-postgres Laplace-Engine; do
  b="$LAPLACE_BUILD/$r/icx-release"
  mark="$b/.contract"
  if [ -d "$b" ] && { [ ! -f "$mark" ] || [ "$(cat "$mark")" != "$contract" ]; }; then
    echo "$r: the build tree was configured under another contract: made fresh"
    rm -rf "$b"
  fi
  cmake -S "$LAPLACE_SRC/$r" -B "$b" -G Ninja -DCMAKE_TOOLCHAIN_FILE="$here/toolchain/laplace.cmake" -DCMAKE_BUILD_TYPE=RelWithDebInfo -DLaplaceNative_DIR="$native/lib/cmake/LaplaceNative" -DLAPLACE_NATIVE="$LAPLACE_SRC/Laplace-Native" -DLAPLACE_OPERATIONS="$here" -DLAPLACE_TIER0="$LAPLACE_TIER0" -DLAPLACE_RECIPES="$LAPLACE_SRC/Laplace-Engine/recipes"
  cmake --build "$b"
  # The PostgreSQL module legitimately leaves backend symbols unresolved.
  # Reject forbidden SVML calls here, before installing a broken module.
  if [ "$r" = Laplace-postgres ]; then
    symbols=$(nm -D --undefined-only "$b/laplace.so")
    case "$symbols" in
      *__svml_*)
        echo "Laplace-postgres requires SVML despite the floating-point contract:" >&2
        printf '%s\n' "$symbols" | grep '__svml_' >&2
        exit 1 ;;
    esac
  fi
  printf '%s' "$contract" > "$mark"
done
# Installed by same-filesystem atomic rename, never by overwriting in place:
# a backend that has the old library mapped keeps the old inode.
[ "${1:-}" = install ] && { stage=$(mktemp -d); DESTDIR=$stage cmake --install "$LAPLACE_BUILD/Laplace-postgres/icx-release" >/dev/null
  control=$(find "$stage" -type f -name laplace.control)
  [ -f "$control" ] || { echo 'Expected one staged extension control file' >&2; exit 1; }
  # Generate once from the incoming Native generation, before publishing
  # either the PG default or the operator CLI's image beside its Tier 0.
  routes=$(dirname "$control")/laplace.routes
  (
    if [ -n "${LAPLACE_PREPARED_INPUTS:-}" ]; then
      export LAPLACE_TIER0="$LAPLACE_PREPARED_INPUTS/tier0.bin"
      export LAPLACE_FLAGS="$LAPLACE_PREPARED_INPUTS/tier0.flags"
      export LAPLACE_HIGHWAY="$LAPLACE_PREPARED_INPUTS/tier0.highway"
    fi
    "$LAPLACE_BUILD/Laplace-Engine/icx-release/laplace" firmware --operation pull \
      --firmware "$LAPLACE_FIRMWARE" --routes "$routes" >/dev/null
  )
  [ -s "$routes" ] || { echo 'No compiled pull routes' >&2; exit 1; }
  (
    target="${LAPLACE_TIER0%.bin}.routes"
    mkdir -p "$(dirname "$target")"
    fresh=$(mktemp "$target.XXXXXX")
    trap 'rm -f -- "$fresh"' EXIT
    install -m 0664 "$routes" "$fresh"
    mv -f -- "$fresh" "$target"
  )
  (cd "$stage" && find . -type f) | while read -r f; do
    dst="/${f#./}"
    mkdir -p "$(dirname "$dst")"
    cp -p "$stage/$f" "$dst.new.$$"
    mv -f "$dst.new.$$" "$dst"
  done; rm -rf "$stage"; }
"$LAPLACE_BUILD/Laplace-Engine/icx-release/laplace" 2>&1 | tail -5
