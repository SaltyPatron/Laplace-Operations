#!/usr/bin/env bash
# Run on the GCP control host. A single zonal disk, attached independently of VM lifetime.
set -euo pipefail
[[ $(hostname -s) == hart-server && $# == 3 && $3 == hart-cloud ]]
project=$1 zone=$2 instance=$3
disk=$instance-data
gcloud_bin=${GCLOUD_BIN:-$HOME/google-cloud-sdk/bin/gcloud}
compute() { "$gcloud_bin" compute "$@" --project="$project"; }
vm() { compute instances describe "$instance" --zone="$zone" --format="$1"; }
[[ $(vm 'value(status)') == RUNNING ]]
existing=$(compute disks list --filter="name=$disk" --format='value(zone.basename())')
if [[ -z $existing ]]; then
    compute disks create "$disk" --zone="$zone" --type=hyperdisk-balanced --size=250GB \
        --provisioned-iops=3000 --provisioned-throughput=140
else
    [[ $existing == "$zone" ]] || { echo 'Unexpected disk zone' >&2; exit 1; }
fi
describe() { compute disks describe "$disk" --zone="$zone" --format="$1"; }
[[ $(describe 'value(type.basename(),sizeGb,provisionedIops,provisionedThroughput,status)') == $'hyperdisk-balanced\t250\t3000\t140\tREADY' ]] ||
    { echo 'Disk configuration mismatch' >&2; exit 1; }
if [[ -z $(describe 'value(users)') ]]; then
    compute instances attach-disk "$instance" --disk="$disk" --device-name="$disk" --zone="$zone"
fi
vm 'json(disks)' | python3 -c '
import json, sys
name = sys.argv[1]
matches = [d for d in json.load(sys.stdin)["disks"] if d["deviceName"] == name]
if len(matches) != 1 or matches[0]["source"].split("/")[-1] != name or matches[0]["boot"] or matches[0]["autoDelete"] or matches[0]["mode"] != "READ_WRITE":
    raise SystemExit("Unexpected database disk attachment")
print("Attached", name, "read/write, retained when VM deleted")' "$disk"
describe 'table(name,zone.basename(),sizeGb,type.basename(),provisionedIops,provisionedThroughput,users.basename())'
