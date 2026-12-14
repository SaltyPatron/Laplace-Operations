"""Check release metadata without fetching datasets or changing the selected release."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.parse
import urllib.request

OPS = Path(__file__).resolve().parents[1]


def read(url, as_json=True):
    with urllib.request.urlopen(url, timeout=25) as response:
        return json.load(response) if as_json else response.read().decode("utf-8")


def github(path, select):
    return json.loads(subprocess.check_output(["gh", "api", path, "--jq", select], encoding="utf-8"))


def ud():
    page = read("https://universaldependencies.org/download.html", False)
    matches = re.findall(r'Version (\d+\.\d+) treebanks are available at.*?hdl\.handle\.net/(11234/1-\d+)', page)
    if not matches:
        raise ValueError("No current UD record")
    version, handle = matches[0]
    base = "https://lindat.mff.cuni.cz/repository/server/api/"
    item = read(base + "pid/find?" + urllib.parse.urlencode({"id": handle}))
    if item["name"] != "Universal Dependencies " + version or item["handle"] != handle:
        raise ValueError("Mismatched UD version and handle")
    bundles = read(base + "core/items/" + item["id"] + "/bundles")["_embedded"]["bundles"]
    bundle, = [row for row in bundles if row["name"] == "ORIGINAL"]
    files = read(base + "core/bundles/" + bundle["uuid"] + "/bitstreams")["_embedded"]["bitstreams"]
    return dict(version=version, handle=handle, files={row["name"]: dict(url=row["_links"]["content"]["href"],
                size=row["sizeBytes"], checksum=row["checkSum"]) for row in files})


def unicode_inputs(version):
    def inspect(url):
        request = urllib.request.Request(url, headers={"Range":"bytes=0-511"})
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                data = response.read(512)
                if url.endswith(".zip"):
                    return url, "archive" if data.startswith(b"PK") else "unexpected archive header"
                if b"<html" in data.lower():
                    return url, "unexpected HTML"
                return url, data.decode("utf8","replace").splitlines()[:5]
        except OSError as error:
            return url, str(error)
    paths = [(re.sub(r"\d+\.\d+\.\d+", version, row.split("\t")[2])) for row in
             (OPS / "data.tsv").read_text().splitlines() if row.startswith("UCD\tfile\t")]
    if not paths:
        raise ValueError("No declared UCD files")
    with ThreadPoolExecutor(3) as pool:
        return dict(pool.map(inspect, paths))


def observe(snapshot=None):
    result, errors = {}, {}
    def check(name, fn):
        try:
            result[name] = fn()
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
            errors[name] = str(exc)
    check("UD", ud)
    check("UCD", lambda: re.findall(r'Unicode(?:®|&reg;)?\s+(\d+\.\d+\.\d+)',
           read("https://www.unicode.org/versions/latest/", False))[0])
    for repo in ("icu", "cldr"):
        check(repo, lambda: github(f"repos/unicode-org/{repo}/releases/latest",
                                   '{tag_name, published_at, prerelease, html_url}'))
    if result.get("UCD"):
        check("unicode_inputs", lambda: unicode_inputs(result["UCD"]))
    for line in (OPS / "data.tsv").read_text(encoding="utf-8-sig").splitlines():
        if not line or line.startswith("#"):
            continue
        name, method, origin, target = line.split("\t")
        if method == "git" and origin.startswith("https://github.com/"):
            path = "repos/" + origin.removeprefix("https://github.com/") + "/commits?per_page=1"
            def revision():
                head = github(path, '.[0] | {sha, date: .commit.committer.date, url: .html_url}')
                return dict(pin=target.split("@")[-1], head=head, matches=target.endswith("@" + head["sha"]))
            check(name, revision)
        if method == "release" and origin.startswith("https://api.github.com/"):
            def release():
                metadata = github(origin.removeprefix("https://api.github.com/"),
                                  '{tag_name,published_at,html_url,assets:[.assets[]|{name,size,digest}]}')
                selected, = [asset for asset in metadata.pop("assets") if fnmatch.fnmatchcase(asset["name"], target)]
                metadata["asset"] = selected
                if snapshot:
                    metadata["matches"] = any(Path(path).name == selected["name"] and
                        [selected["size"], selected["digest"]] == [size, "sha256:" + sha]
                        for path, (size, sha) in snapshot["files"].items())
                return metadata
            check(name, release)
    return dict(observed_utc=datetime.now(timezone.utc).isoformat(), releases=result, errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Compare an acquisition manifest to published asset digests")
    args = parser.parse_args()
    report = observe(json.loads(args.snapshot.read_text()) if args.snapshot else None)
    print(json.dumps(report, indent=2))
    sys.exit(int(bool(report["errors"])))
