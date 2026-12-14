"""Read GCE CPU and disk samples for a UTC ingest window on the configured control host."""
import argparse
import datetime
import json
from pathlib import Path
import subprocess
import urllib.parse
import urllib.request

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("project")
parser.add_argument("zone")
parser.add_argument("instance")
parser.add_argument("start")
parser.add_argument("end")
parser.add_argument("--gcloud", default=str(Path.home() / "google-cloud-sdk/bin/gcloud"))
args = parser.parse_args()
for value in (args.start, args.end):
    datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def gcloud(*command):
    return subprocess.check_output([args.gcloud, *command], text=True).strip()


vm = gcloud("compute", "instances", "describe", args.instance, "--zone", args.zone,
            "--project", args.project, "--format=value(id)")
token = gcloud("auth", "print-access-token")
base = "https://monitoring.googleapis.com/v3/projects/" + urllib.parse.quote(args.project, safe="") + "/timeSeries"
samples = {}
missing = []
for metric in ("cpu/utilization", "disk/average_io_latency", "disk/average_io_queue_depth",
               "disk/read_ops_count", "disk/write_ops_count", "disk/read_bytes_count",
               "disk/write_bytes_count", "disk/max_write_bytes_count", "disk/max_write_ops_count"):
    params = {"interval.startTime": args.start, "interval.endTime": args.end,
              "filter": f'metric.type="compute.googleapis.com/instance/{metric}" AND resource.labels.instance_id="{vm}"'}
    found = False
    while True:
        req = urllib.request.Request(base + "?" + urllib.parse.urlencode(params),
                                     headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=25) as response:
            data = json.load(response)
        if data.get("executionErrors"):
            raise SystemExit("Incomplete metric query: " + metric)
        for series in data.get("timeSeries", []):
            device = series["metric"].get("labels", {}).get("device_name", "vm")
            for point in series.get("points", []):
                found = True
                row = samples.setdefault(point["interval"]["endTime"], {}).setdefault(device, {})
                key = metric.split("/")[-1]
                if key in row:
                    raise ValueError(f"Multiple series for {device} and {metric}")
                row[key] = float(next(iter(point["value"].values())))
                if series["metricKind"] == "DELTA":
                    span = point["interval"]
                    end, start = [datetime.datetime.fromisoformat(span[k].replace("Z", "+00:00"))
                                  for k in ("endTime", "startTime")]
                    row[key + "_seconds"] = (end - start).total_seconds()
        if not data.get("nextPageToken"):
            break
        params["pageToken"] = data["nextPageToken"]
    if not found:
        missing.append(metric)
print(json.dumps(dict(samples=samples, missing=missing), sort_keys=True))
