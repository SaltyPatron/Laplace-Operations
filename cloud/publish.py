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
CORPORA_FILES = {
    "alpoge": ["corpora/alpoge.py", "corpora/unpack_alpoge.py", "corpora/alpoge.sha256", "corpora/riemann.py"],
    "erh": ["corpora/riemann.py"],
    "openmath": ["corpora/openmath.py", "corpora/openmath.sha256"],
    "unicode-math": ["corpora/unicode_math.py"],
    "wikidata-cartridge": ["corpora/wikidata_cartridge.py", "corpora/wikidata_cartridges.json"],
    "metamath": ["corpora/metamath.py"],
    "oeis": ["corpora/oeis.py"],
    "mathlib4": ["corpora/mathlib4.py"],
    "the-algorithms": ["corpora/the_algorithms.py"],
    "notation": ["corpora/notation.tsv"],
    "gutenberg": ["gutenberg.tsv"],
}
HEAVY_KINDS = {"alpoge", "mathlib4", "the-algorithms", "gutenberg", "metamath", "oeis", "wikidata-cartridge"}
BOOT = """
import os,json,gzip,base64,shutil,subprocess,sys
from pathlib import Path
for name,content in json.loads(gzip.decompress(base64.b64decode(os.environ["PACKAGE"]))).items():
    p=Path(name)
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_text(content)
_, rows = json.loads(Path("selection.json").read_text())
kinds = {row[1] for row in rows}
apt_pkgs = []
if "gutenberg" in kinds and not shutil.which("rsync"):
    apt_pkgs.append("rsync")
if (kinds & {"git", "mathlib4", "the-algorithms"}) and not shutil.which("git"):
    apt_pkgs.append("git")
if apt_pkgs:
    subprocess.run(["apt-get","update","-qq"], check=True)
    subprocess.run(["apt-get","install","-y","--no-install-recommends",*apt_pkgs], check=True)
subprocess.run([sys.executable,"-B","cloud/publisher.py"], check=True)
"""


def package_files(rows):
    extra = []
    for row in rows:
        for rel in CORPORA_FILES.get(row[1], ()):
            if rel not in extra:
                extra.append(rel)
    return [*FILES, *extra]


def build_config(project, bucket, files, rows=None):
    payload = base64.b64encode(gzip.compress(json.dumps(files).encode(), mtime=0)).decode()
    if len(payload) > 65000:
        raise ValueError(f"Acquisition package exceeds builder environment limit ({len(payload)} > 65000)")
    heavy = bool(rows and any(row[1] in HEAVY_KINDS for row in rows))
    machine = "E2_STANDARD_4" if heavy else "E2_STANDARD_2"
    timeout = "3600s" if heavy else "600s"
    return dict(serviceAccount=f"projects/{project}/serviceAccounts/laplace-corpus-publisher@{project}.iam.gserviceaccount.com",
                steps=[dict(id="acquire", name=IMAGE, entrypoint="python3", args=["-c", BOOT],
                            env=["PACKAGE=" + payload, "RELEASE=$BUILD_ID", "BUCKET=" + bucket])],
                options=dict(logging="CLOUD_LOGGING_ONLY", machineType=machine), timeout=timeout)


def submit(args):
    cfg = json.loads((OPS / "cloud/installation.json").read_text())
    project, region = cfg["LAPLACE_GCP_PROJECT"], cfg["LAPLACE_CLOUD_ZONE"].rsplit("-", 1)[0]
    flags = ["--project=" + project, "--region=" + region]
    if not args.release:
        _, rows = json.loads((OPS / "selection.json").read_text())
        names_to_pack = [*package_files(rows), "data.tsv", "selection.json"]
        files = {name: (OPS / name).read_text(encoding="utf-8") for name in names_to_pack}
        config = OPS / "build.json"
        config.write_text(json.dumps(build_config(project, args.bucket, files, rows)))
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
    files = list(package("Laplace-Operations", OPS, [*package_files(rows), "cloud/publish.py", "cloud/installation.json"]))
    files.extend([("Laplace-Operations/selection.json", json.dumps([sets, rows]).encode()),
                  ("Laplace-Operations/data.tsv", "".join("\t".join(row)+"\n" for row in rows).encode())])
    command = ["python3", "-B", "cloud/publish.py", "--worker", "--gcloud", args.gcloud,
               "--control", args.control, "--bucket", args.bucket]
    if args.release:
        command.extend(["--release", args.release])
    if args.pin_only:
        command.append("--pin-only")
    exec_timeout = 3900 if any(row[1] in HEAVY_KINDS for row in rows) else 1500
    result = execute(args.control, files, command, timeout=exec_timeout)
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
