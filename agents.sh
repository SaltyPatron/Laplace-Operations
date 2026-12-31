#!/bin/bash
# The repositories' agents on this machine: one GitHub Actions runner per repository, all as $LAPLACE_AGENT_USER,
# separate from anyone's development environment. Declared in laplace.env; converged here; needs root for the user's
# directories, the services and the one right the Engine's runner has.
#
#   sudo ./agents.sh                    every repository of $LAPLACE_REPOS: directory, environment, runner, registration, service, rights
#   sudo ./agents.sh Laplace-postgres   one of them
#   sudo ./agents.sh status             each runner as this machine and as GitHub see it; and every repository of
#                                       $LAPLACE_GITHUB with a self-hosted workflow, so one without a runner here, or not
#                                       in LAPLACE_REPOS at all, is said loudly and the status fails
#   sudo ./agents.sh remove [REPO]      unregister and remove one, or all
#
# Runner programs live in $LAPLACE_AGENT_HOME/<repo>/runner. Bulk work/build trees
# use $LAPLACE_WORK/agents/<repo> and $LAPLACE_BUILD/agents/<repo> on the declared volumes.
# The database, dependencies and data are the machine's, through the shared
# group setup.sh gives them. Registration needs a token from GitHub for each repository: gh, logged in as someone who
# administers them, fetches it; or LAPLACE_AGENT_TOKEN_<REPO with - as _>. Laplace-postgres, Laplace-Engine and
# Laplace-Operations check out the repositories they build beside themselves; a workflow's own token reads only its
# repository, so the operator's gh credential (or LAPLACE_CHECKOUT_TOKEN) is put in those as the secret
# LAPLACE_CHECKOUT. What was done is kept under $LAPLACE_WORK/logs/root.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
. "$here/machine-config.sh"
machine_config_permissions
. "$here/laplace.env"
op=${SUDO_USER:-$(id -un)}; user=$LAPLACE_AGENT_USER; group=$LAPLACE_GROUP; agent_home=$LAPLACE_AGENT_HOME; owner=$LAPLACE_GITHUB
mkdir -p "$LAPLACE_WORK/logs/root"; log=$LAPLACE_WORK/logs/root/agents-$(date -u +%Y%m%dT%H%M%SZ).log; exec > >(tee "$log") 2>&1
say(){ printf '  %-46s %s\n' "$1" "$2"; }
part(){ echo; echo "=== $1   $(date -u +%H:%M:%S)"; }
as_agent(){ su -s /bin/bash "$user" -c "$*" </dev/null; }
as_op(){ su -s /bin/bash "$op" -c "$*" </dev/null; }
gh_op(){ as_op "gh $*"; }

# the runner's release, once per run
runner_version(){ [ -n "${RUNNER_VERSION:-}" ] || RUNNER_VERSION=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | sed -n 's/.*"tag_name": *"v\([^"]*\)".*/\1/p'); echo "$RUNNER_VERSION"; }

# Move existing data once; keep old absolute cache paths resolving to the same
# files. Never merge two populated trees or copy an already migrated tree again.
agent_move_storage() {
  local old=$1 target=$2
  if [[ -L "$old" ]]; then
    [[ $(readlink -f "$old") == $(readlink -f "$target") ]] || { echo "Unexpected runner storage link: $old" >&2; return 1; }
  elif [[ -e "$old" ]]; then
    [[ ! -e "$target" && ! -L "$target" ]] || { echo "Runner storage collision: $old and $target" >&2; return 1; }
    mkdir -p "$(dirname "$target")"
    mv -T -- "$old" "$target"
    ln -s -- "$target" "$old"
  else
    mkdir -p "$target"
  fi
}

# Engine and MCP snapshot prepared code grammars alongside their own recipe
# grammars. Give each runner private copies, never a link to the shared tree.
agent_grammar_inputs() {
  case "$1" in
    Laplace-Engine|Laplace-MCP) agent_prepare_grammars "$2" "$3/grammars" ;;
  esac
}
agent_prepare_grammars() (
  set -eu
  local source=$1 target=$2 stage prefix
  local -a as_runner=() files
  if (( EUID == 0 )); then as_runner=(runuser -u "$user" --); fi
  [[ ! -L "$target" ]] || { echo "Unexpected grammar link: $target" >&2; exit 1; }
  if compgen -G "$target/*.so" >/dev/null; then exit 0; fi
  shopt -s nullglob
  files=("$source"/*.so)
  # On a new host setup may have installed only the modular package so far.
  if (( ! ${#files[@]} )) && [[ -r /etc/laplace/modular.json ]]; then
    prefix=$(jq -er '.prefix | select(startswith("/"))' /etc/laplace/modular.json)
    source="$prefix/current/share/grammars"
    files=("$source"/*.so)
  fi
  (( ${#files[@]} )) || { echo "No prepared grammars in $source" >&2; exit 1; }
  if [[ -f "$source/pdfium.so" ]]; then
    [[ -s "$source/pdfium-LICENSES.txt" ]] || { echo 'Missing PDFium redistribution notices' >&2; exit 1; }
    files+=("$source/pdfium-LICENSES.txt")
  fi
  stage=$("${as_runner[@]}" mktemp -d "${target}.XXXXXXXX")
  trap '"${as_runner[@]}" rm -r -- "$stage"' EXIT
  "${as_runner[@]}" cp --reflink=auto --preserve=mode,timestamps -- "${files[@]}" "$stage/"
  "${as_runner[@]}" chmod 2775 "$stage"
  "${as_runner[@]}" mv -T "$stage" "$target"
  trap - EXIT
)

# ---------------------------------------------------------------------------------------------- one repository
agent(){ repo=$1; part "$repo"
  id "$user" >/dev/null 2>&1 || { echo "no user $user: sudo ./setup.sh packages first"; exit 1; }
  gh_op "api repos/$owner/$repo --jq .name" >/dev/null 2>&1 || { say "$owner/$repo" "NOT ON GITHUB: gh repo create $owner/$repo --private --source $LAPLACE_SRC/$repo --push, then again"; return; }
  d=$agent_home/$repo; r=$d/runner
  agent_work=$LAPLACE_WORK/agents/$repo; agent_build=$LAPLACE_BUILD/agents/$repo
  # A registered listener must be idle and stopped before its workspace moves.
  # Keep its registration and credentials; update only the local work directory.
  if [[ -f "$r/.runner" ]] && { [[ $(jq -r .workFolder "$r/.runner") != "$agent_work" ]] || ! grep -Fxq "LAPLACE_BUILD=$agent_build" "$r/.env"; }; then
    processes=$(ps -u "$user" -o args= || true)
    if awk -v worker="$r/bin/Runner.Worker" '$1 == worker {found=1} END {exit !found}' <<<"$processes"; then
      echo "Runner $repo has an active job; retry setup after it finishes" >&2; return 1
    fi
    unit=$(cat "$r/.service")
    systemctl stop "$unit"
    agent_move_storage "$d/work" "$agent_work"
    agent_move_storage "$d/build" "$agent_build"
    jq --arg work "$agent_work" '.workFolder=$work' "$r/.runner" > "$r/.runner.new"
    chmod --reference="$r/.runner" "$r/.runner.new"
    chown --reference="$r/.runner" "$r/.runner.new"
    mv -f "$r/.runner.new" "$r/.runner"
  fi
  # the directories: the agent's, the shared group's, group-writable, so the operator reads its logs and builds
  install -d -o "$user" -g "$group" -m 2775 "$agent_home" "$d" "$r" "$LAPLACE_WORK/agents" "$LAPLACE_BUILD/agents" "$agent_work" "$agent_build"
  agent_grammar_inputs "$repo" "$LAPLACE_GRAMMARS" "$agent_build"
  # the environment every job on this runner gets (the runner reads .env at its root): its own builds and work, the
  # machine's dependencies and data; its checkouts are the workspace, which the workflow names as LAPLACE_SRC.
  # Not the database: that is laplace.env's alone, so a job reads the one name every operator reads
  cat > "$r/.env" <<EOF
LAPLACE_BUILD=$agent_build
LAPLACE_WORK=$agent_work
LAPLACE_DEPSRC=$LAPLACE_DEPSRC
LAPLACE_BLAKE3_DIR=$LAPLACE_BLAKE3_DIR
LAPLACE_COREMATH=$LAPLACE_COREMATH
LAPLACE_TREESITTER=$LAPLACE_TREESITTER
LAPLACE_DEPS=$LAPLACE_DEPS
LAPLACE_ICU_DIR=$LAPLACE_ICU_DIR
LAPLACE_DATA=$LAPLACE_DATA
LAPLACE_MODELS=$LAPLACE_MODELS
LAPLACE_PG_DIR=$LAPLACE_PG_DIR
LAPLACE_TIER0=$LAPLACE_WORK/tier0/tier0.bin
LAPLACE_GRAMMARS=$agent_build/grammars
EOF
  chown "$user:$group" "$r/.env"; say "environment" "$r/.env"
  # the runner's release
  if [ ! -x "$r/config.sh" ]; then
    v=$(runner_version)
    curl -fsSL -o "$r/runner.tgz" "https://github.com/actions/runner/releases/download/v$v/actions-runner-linux-x64-$v.tar.gz"
    chown "$user:$group" "$r/runner.tgz"; as_agent "tar xzf $r/runner.tgz -C $r"; rm -f "$r/runner.tgz"
    "$r/bin/installdependencies.sh" >/dev/null 2>&1 || true
    say "runner" "$v unpacked"
  else say "runner" "$(cat "$r/bin/Runner.Listener.deps.json" 2>/dev/null | sed -n 's/.*"Runner.Listener\/\([0-9.]*\)".*/\1/p' | head -1) present"; fi
  # registered with its repository, named for this machine, labelled with the repository
  name=$(hostname)-$repo
  if [ ! -f "$r/.runner" ]; then
    var=LAPLACE_AGENT_TOKEN_$(echo "$repo" | tr - _); token=${!var:-}
    [ -n "$token" ] || token=$(gh_op "api -X POST repos/$owner/$repo/actions/runners/registration-token --jq .token" 2>/dev/null || true)
    if [ -z "$token" ]; then say "registration" "NO TOKEN: gh auth login as an administrator of $owner/$repo, or $var=..., and run again"; return; fi
    lv=LAPLACE_AGENT_LABELS_$(echo "$repo" | tr - _); labels=$LAPLACE_AGENT_LABELS,$repo${!lv:+,${!lv}}
    # Cloud is a host target independently of an application's deployment tier.
    [[ $(hostname -s) != hart-cloud ]] || labels="$labels,cloud"
    as_agent "cd $r && ./config.sh --unattended --url https://github.com/$owner/$repo --token $token --name $name --labels $labels --work $agent_work --replace" >/dev/null
    say "registration" "$name on $owner/$repo, labels $labels"
  else say "registration" "$(sed -n 's/.*"agentName": *"\([^"]*\)".*/\1/p' "$r/.runner") on $owner/$repo"; fi
  # its service
  ( cd "$r"; [ -f .service ] || ./svc.sh install "$user" >/dev/null; ./svc.sh status 2>/dev/null | grep -q "active (running)" || ./svc.sh start >/dev/null )
  say "service" "$(cat "$r/.service" 2>/dev/null)   $(cd "$r" && ./svc.sh status 2>/dev/null | grep -o 'active ([a-z]*)' | head -1)"
  # its rights: none. An agent never has root: what needs root is setup.sh, run by a person (setup.sh rights says so for
  # every agent, and removes what said otherwise). Its unit is root's and read-only, so no member of the group edits it.
  unit=$(cat "$r/.service" 2>/dev/null); [ -n "$unit" ] && [ -f "/etc/systemd/system/$unit" ] && { chown root:root "/etc/systemd/system/$unit"; chmod 644 "/etc/systemd/system/$unit"; }
  # A job that runs out of memory is that job's failure, not the listener's: the kernel's OOM killer took a benchmark
  # worker on hart-cloud and systemd stopped the whole unit with it (2026-10-10). The listener stays up and reports the
  # job failed; the kernel prefers the job's processes over the listener.
  if [ -n "$unit" ]; then install -d "/etc/systemd/system/$unit.d"
    printf '[Service]\nOOMPolicy=continue\nOOMScoreAdjust=-500\nRestart=on-failure\nRestartSec=10\n' > "/etc/systemd/system/$unit.d/laplace.conf.new"
    if ! cmp -s "/etc/systemd/system/$unit.d/laplace.conf.new" "/etc/systemd/system/$unit.d/laplace.conf"; then
      mv -f "/etc/systemd/system/$unit.d/laplace.conf.new" "/etc/systemd/system/$unit.d/laplace.conf"; systemctl daemon-reload; say "unit" "OOMPolicy=continue, Restart=on-failure (takes effect at the unit's next start)"
    else rm -f "/etc/systemd/system/$unit.d/laplace.conf.new"; fi; fi
  rm -f /etc/sudoers.d/laplace-agent
  say "rights" "none: root is setup.sh's, run by a person; unit root's, 644"
  # the secret that reads the private repositories it checks out beside itself
  # (Laplace-Native too: it checks out Laplace-Operations, and every code repository's main sends Laplace-Operations the
  # repository_dispatch that deploys this machine with it)
  case $repo in Laplace-Native|Laplace-postgres|Laplace-Engine|Laplace-Operations|Laplace|Laplace-MCP|Laplace-UCI|Laplace-UI)
    if gh_op "secret list -R $owner/$repo" 2>/dev/null | grep -q "^LAPLACE_CHECKOUT"; then say "secret LAPLACE_CHECKOUT" "set"
    else tok=${LAPLACE_CHECKOUT_TOKEN:-$(gh_op "auth token" 2>/dev/null || true)}              # the operator's own gh credential reads them
      if [ -n "$tok" ]; then as_op "gh secret set LAPLACE_CHECKOUT -R $owner/$repo -b '$tok'" >/dev/null && say "secret LAPLACE_CHECKOUT" "set from the operator's gh login"
      else say "secret LAPLACE_CHECKOUT" "NOT SET: gh auth login, and run again"; fi; unset tok; fi ;;
  esac
}
status(){ part status; local missing=0 r repo local_state remote wf
  for repo in $LAPLACE_REPOS; do r=$agent_home/$repo/runner
    local_state=$( [ -f "$r/.runner" ] && (cd "$r" && ./svc.sh status 2>/dev/null | grep -o 'active ([a-z]*)' | head -1) || echo "not registered")
    remote=$(gh_op "api repos/$owner/$repo/actions/runners --jq '.runners[] | select(.name == \"$(hostname)-$repo\") | .status + \", busy \" + (.busy|tostring)'" 2>/dev/null || echo "not seen")
    say "$repo" "here: ${local_state:-stopped}   GitHub: ${remote:-not registered}"
    case "$local_state $remote" in *"active (running)"*online*) ;; *) [ -z "$(selfhosted "$repo")" ] || { missing=1; say "  MISSING" "$repo has self-hosted workflows ($(selfhosted "$repo" | tr '
' ' ')) and no runner online here: sudo ./agents.sh $repo"; } ;; esac
  done
  # every repository of the owner with a self-hosted workflow must be declared: one that is not has no runner anywhere
  for repo in $(gh_op "repo list $owner --limit 200 --no-archived --json name --jq '.[].name'" 2>/dev/null); do
    echo " $LAPLACE_REPOS " | grep -q " $repo " && continue
    wf=$(selfhosted "$repo"); [ -n "$wf" ] || continue
    missing=1; say "  NOT DECLARED" "$owner/$repo has self-hosted workflows ($(echo "$wf" | tr '
' ' ')): add it to LAPLACE_REPOS (laplace.env), then sudo ./agents.sh $repo"
  done
  [ "$missing" = 0 ] && say "every repository" "with a self-hosted workflow has its runner" || say "RUNNERS MISSING" "see above"
  return $missing
}
# the workflows of a repository whose jobs target a Laplace self-hosted runner (their file names), from GitHub
selfhosted(){ local f c
  for f in $(gh_op "api repos/$owner/$1/contents/.github/workflows --jq '.[].path'" 2>/dev/null); do
    c=$(gh_op "api repos/$owner/$1/contents/$f --jq .content" 2>/dev/null | base64 -d 2>/dev/null) || true
    if grep -qiE 'runs-on:.*self-hosted.*laplace' <<<"$c"; then basename "$f"; fi; done; }
remove(){ repo=$1; part "remove $repo"; r=$agent_home/$repo/runner
  [ -d "$r" ] || { say "$repo" "nothing here"; return; }
  ( cd "$r"; [ -f .service ] && { ./svc.sh stop >/dev/null 2>&1 || true; ./svc.sh uninstall >/dev/null 2>&1 || true; } )
  if [ -f "$r/.runner" ]; then
    token=$(gh_op "api -X POST repos/$owner/$repo/actions/runners/remove-token --jq .token" 2>/dev/null || true)
    [ -n "$token" ] && as_agent "cd $r && ./config.sh remove --token $token" >/dev/null && say "registration" "removed from $owner/$repo" || say "registration" "could not unregister: remove $(hostname)-$repo on GitHub"
  fi
  rm -rf "${agent_home:?}/${repo:?}" "${LAPLACE_WORK:?}/agents/${repo:?}" "${LAPLACE_BUILD:?}/agents/${repo:?}"; say "$repo" "removed"
}

case ${1:-all} in
  all)     for repo in $LAPLACE_REPOS; do agent "$repo"; done; rc=0; status || rc=$? ;;
  status)  rc=0; status || rc=$? ;;
  remove)  shift; for repo in ${*:-$LAPLACE_REPOS}; do remove "$repo"; done ;;
  *)       for repo in "$@"; do echo " $LAPLACE_REPOS " | grep -q " $repo " || { echo "$repo is not in LAPLACE_REPOS"; exit 2; }; agent "$repo"; done; rc=0; status || rc=$? ;;
esac
echo; echo "=== done   $(date -u +%H:%M:%S)   $log"
exit ${rc:-0}
