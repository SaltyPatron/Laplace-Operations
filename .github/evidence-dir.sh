#!/usr/bin/env bash
# Private per-attempt storage survives job cleanup, including a failed readback.
set -euo pipefail
umask 077
[[ $GITHUB_JOB =~ ^[a-zA-Z0-9_-]+$ && $GITHUB_RUN_ID =~ ^[0-9]+$ && $GITHUB_RUN_ATTEMPT =~ ^[0-9]+$ ]]
home=$(getent passwd "$(id -u)" | cut -d: -f6)
root="${home:?}/.local/state/laplace-ci/operations/$GITHUB_JOB"
mkdir -p "$root"
[[ -O "$root" && ! -L "$root" ]]
chmod 700 "$root"
find "$root" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended -regex '.*/[0-9]+-[0-9]+' -mtime +1 -exec rm -r -- {} +
out="$root/$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
mkdir "$out"
echo "Job evidence on $(hostname -s) in $out" >&2
printf '%s\n' "$out"
