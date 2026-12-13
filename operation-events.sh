# Sourced by the Linux operators under set -e. Console data stays on the
# caller's streams. Only fixed operation/step names and status reach syslog.
laplace_operation_event() {
  printf '{"operation_id":"%s","operation":"%s","phase":"%s","step":"%s","exit_code":%s}\n' \
    "$laplace_operation_id" "$laplace_operation_name" "$1" "$laplace_operation_step" "$2" |
    logger --socket-errors=on -t laplace-ops ||
    printf 'System log unavailable for %s %s %s\n' "$laplace_operation_id" "$1" "$laplace_operation_step" >&2
}

laplace_operation_finish() {
  trap - EXIT
  laplace_operation_event exit "$1"
  exit "$1"
}

laplace_operation_start() {
  case "$1" in ''|*[!a-z0-9_-]*) echo 'Invalid operation name' >&2; return 2 ;; esac
  laplace_operation_name=$1
  laplace_operation_id=$(cat /proc/sys/kernel/random/uuid)
  laplace_operation_step=
  trap 'laplace_operation_finish "$?"' EXIT
  printf '%s operation %s\n' "$laplace_operation_name" "$laplace_operation_id"
  laplace_operation_event start null
}

laplace_step() {
  case "$1" in ''|*[!a-z0-9_-]*) echo 'Invalid operation step' >&2; return 2 ;; esac
  laplace_operation_step=$1
  shift
  laplace_operation_event step_started null
  printf '\n=== %s   %s\n' "$laplace_operation_step" "$(date -u +%H:%M:%S)"
  # No pipeline or conditional here. Preserve errexit inside shell functions
  # and propagate the actual failure to the EXIT trap, including nested calls.
  ( "$@" )
  laplace_operation_event step_finished 0
  laplace_operation_step=
}
