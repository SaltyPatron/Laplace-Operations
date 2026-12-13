#!/usr/bin/env bash
# Operator and GitHub leases occupy separate keys. Never release another run.
set -euo pipefail
: "${PROJECT:?}" "${INSTANCE:?}" "${ZONE:?}" "${OPERATION:?}" "${MINUTES:?}"
[[ "$OPERATION" = acquire || "$OPERATION" = release ]]
[[ "$MINUTES" =~ ^[0-9]+$ && "$MINUTES" -ge 1 && "$MINUTES" -le 360 ]]
if [[ -n ${OPERATOR_LEASE:-} ]]; then
  [[ "$OPERATOR_LEASE" =~ ^[a-f0-9]{32}$ && -z ${GITHUB_ACTIONS:-} ]]
  lease_key="laplace-lease-operator-$OPERATOR_LEASE"
  owner=$OPERATOR_LEASE
else
  [[ "${GITHUB_REPOSITORY_ID:?}" =~ ^[0-9]+$ && "${GITHUB_RUN_ID:?}" =~ ^[0-9]+$ ]]
  lease_key="laplace-lease-${GITHUB_REPOSITORY_ID}-${GITHUB_RUN_ID}"
  owner=$GITHUB_RUN_ID
fi
target=("$INSTANCE" --project="$PROJECT" --zone="$ZONE" --quiet)
if [[ "$OPERATION" = release ]]; then
  gcloud compute instances remove-metadata "${target[@]}" --keys="$lease_key"
  exit 0
fi
gcloud compute instances add-metadata "${target[@]}" --metadata "$lease_key=$owner $(( $(date +%s) + MINUTES * 60 ))"
for attempt in $(seq 1 30); do
  state=$(gcloud compute instances describe "${target[@]}" --format='value(status)')
  case "$state" in
    RUNNING) exit 0 ;;
    TERMINATED) gcloud compute instances start "${target[@]}" ;;
    SUSPENDED) gcloud compute instances resume "${target[@]}" ;;
    STOPPING|STAGING|PROVISIONING|SUSPENDING|REPAIRING) ;;
    *) echo "Unsupported instance state: $state" >&2; exit 1 ;;
  esac
  sleep 5
done
echo 'Cloud worker did not become ready' >&2
exit 1
