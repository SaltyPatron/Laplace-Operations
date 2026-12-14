"""Submit the acquisition script and selected declarations, never local corpus bytes."""
import argparse
import base64
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from publisher import OPS, declarations

IMAGE = "mirror.gcr.io/library/python@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7"
FILES = ["acceptance/gutenberg.py", "data.sh", "archive-checks.tsv", "laplace.env", "machine-env.py", "acceptance/publisher_fetch.py", "cloud/publisher.py"]
BOOT = """
import os,json,gzip,base64,subprocess,sys
from pathlib import Path
for name,content in json.loads(gzip.decompress(base64.b64decode(os.environ["PACKAGE"]))).items():
    p=Path(name)
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_text(content)
if Path("gutenberg.tsv").exists():
    import shutil
    if not shutil.which("rsync"):
        subprocess.run(["apt-get","update","-qq"], check=True)
        subprocess.run(["apt-get","install","-y","--no-install-recommends","rsync"], check=True)
subprocess.run([sys.executable,"-B","cloud/publisher.py"], check=True)
"""


def build_config(project, bucket, files):
    payload = base64.b64encode(gzip.compress(json.dumps(files).encode(), mtime=0)).decode()
    if len(payload) > 65000:
        raise ValueError("Acquisition package exceeds builder environment limit")
    return dict(serviceAccount=f"projects/{project}/serviceAccounts/laplace-corpus-publisher@{project}.iam.gserviceaccount.com",
                steps=[dict(id="acquire", name=IMAGE, entrypoint="python3", args=["-c", BOOT],
                            env=["PACKAGE=" + payload, "RELEASE=$BUILD_ID", "BUCKET=" + bucket])],
                options=dict(logging="CLOUD_LOGGING_ONLY", machineType="E2_STANDARD_2"), timeout="600s")


def submit(args):
    cfg = json.loads((OPS / "cloud/installation.json").read_text())
    project, region = cfg["LAPLACE_GCP_PROJECT"], cfg["LAPLACE_CLOUD_ZONE"].rsplit("-", 1)[0]
    flags = ["--project=" + project, "--region=" + region]
    if not args.release:
        files = {name: (OPS / name).read_text() for name in [*FILES, "data.tsv", "selection.json"]}
        if (OPS / "gutenberg.tsv").exists():
            files["gutenberg.tsv"] = (OPS / "gutenberg.tsv").read_text()
        config = OPS / "build.json"
        config.write_text(json.dumps(build_config(project, args.bucket, files)))
        cmd = [args.gcloud, "builds", "submit", "--no-source", "--async", "--config=" + str(config),
               "--format=value(id)", *flags]
        args.release = subprocess.check_output(cmd, text=True).strip()
    if not re.fullmatch(r"[0-9a-f-]{36}", args.release):
        raise ValueError("Unexpected release ID")
    print(f"Cloud Build {args.release} in {region}", file=sys.stderr, flush=True)
    last = ""
    while True:
        result = json.loads(subprocess.check_output([args.gcloud, "builds", "describe", args.release,
                            *flags, "--format=json"]))
        state = result["status"]
        if state != last:
            print(state, file=sys.stderr, flush=True)
            last = state
        if state == "SUCCESS":
            break
        if state not in ("QUEUED", "PENDING", "WORKING"):
            raise SystemExit(result.get("statusDetail", "Acquisition failed"))
        time.sleep(5)
    uri = f"gs://{args.bucket}/corpus/releases/{args.release}/manifest.json"
    gen = subprocess.check_output([args.gcloud, "storage", "objects", "describe", uri,
                                   "--format=value(generation)"], text=True).strip()
    if not re.fullmatch(r"[1-9][0-9]*", gen):
        raise ValueError("Missing release generation")
    data = subprocess.check_output([args.gcloud, "storage", "cat", f"{uri}#{gen}"])
    manifest = json.loads(data)
    if manifest["release"] != args.release or manifest["bucket"] != args.bucket:
        raise ValueError("Wrong acquisition receipt")
    pin = dict(bucket=args.bucket, release=args.release, manifest_generation=gen,
               manifest_sha256=hashlib.sha256(data).hexdigest())
    if args.pin_only:
        manifest = dict(order=manifest["order"], declarations=manifest["declarations"],
                        count=len(manifest["files"]), release=manifest["release"])
    print(json.dumps([pin, manifest]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bucket", "control", "gcloud"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--release")
    parser.add_argument("--source", action="append", help="Acquire these public recipes independently of admission")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--pin", type=Path, help="Also write the immutable cloud_corpus.py release reference")
    parser.add_argument("--pin-only", action="store_true", help="Keep large object inventories off the operator connection")
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", args.bucket):
        parser.error("Expected a GCS bucket name")
    if args.worker:
        return submit(args)
    if args.pin_only and (args.snapshot or not args.pin):
        parser.error("--pin-only requires --pin and excludes --snapshot")
    if not args.pin_only and (not args.snapshot or args.snapshot.exists() or not args.snapshot.parent.is_dir()):
        parser.error("Choose a new snapshot path in an existing directory")
    if args.pin and (args.pin.exists() or not args.pin.parent.is_dir() or
                     (args.snapshot and args.pin.resolve() == args.snapshot.resolve())):
        parser.error("Choose a distinct new pin path in an existing directory")
    sys.path.insert(0, str(OPS / "installation"))
    from linux_job import execute, package
    names = args.source or json.loads((OPS / "installation/hart-cloud.json").read_text())["required_sources"]
    if len(set(names)) != len(names) or any(not re.fullmatch("[a-z0-9][a-z0-9-]*", n) for n in names):
        parser.error("Expected distinct recipe names")
    sets, rows = declarations(OPS, OPS.parent / "Laplace-Engine/recipes", names)
    files = list(package("Laplace-Operations", OPS, [*FILES, "cloud/publish.py", "cloud/installation.json"]))
    if any(row[1] == "gutenberg" for row in rows):
        files.extend(package("Laplace-Operations", OPS, ["gutenberg.tsv"]))
    files.extend([("Laplace-Operations/selection.json", json.dumps([sets, rows]).encode()),
                  ("Laplace-Operations/data.tsv", "".join("\t".join(row)+"\n" for row in rows).encode())])
    command = ["python3", "-B", "cloud/publish.py", "--worker", "--gcloud", args.gcloud,
               "--control", args.control, "--bucket", args.bucket]
    if args.release:
        command.extend(["--release", args.release])
    if args.pin_only:
        command.append("--pin-only")
    result = execute(args.control, files, command, timeout=1500)
    if result.returncode:
        raise SystemExit(result.returncode)
    pin, manifest = json.loads(result.stdout)
    if manifest["order"] != names or manifest["declarations"] != rows:
        raise ValueError("Published input selection differs from the requested release")
    if args.snapshot:
        with args.snapshot.open("x", encoding="utf-8") as output:
            json.dump(manifest, output, sort_keys=True, indent=2)
            output.write("\n")
    if args.pin:
        with args.pin.open("x", encoding="utf-8") as output:
            json.dump(pin, output, indent=2)
            output.write("\n")
    count = manifest["count"] if args.pin_only else len(manifest["files"])
    print(f"Published {count} files in release {manifest['release']}")


if __name__ == "__main__":
    main()
