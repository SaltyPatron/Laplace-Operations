"""Compare the installed native read catalog with the hosted named-operation API.

Use an enrolled lpm executable with its normal runtime environment. For a paired
run, specify the trusted API origin and pipe a scoped assertion on stdin, or
select --operator explicitly. --test-host uses an isolated OpenBao enrollment
with the built API test host and LAPLACE_TEST_READONLY_DB. Output omits rows.
Cases are addressed by signature. New or removed contracts require review.
"""
import argparse
import base64
import collections
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class Native:
    def __init__(self, binary, seconds, environment=None):
        self.binary = binary
        self.environment = os.environ if environment is None else environment
        self.seconds = seconds
        self.proc = None
        self.sequence = 0

    def close(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                # Windows can still be tearing down the child after a deadline.
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            finally:
                proc.stdout.close()

    def rpc(self, method, params):
        if not self.proc or self.proc.poll() is not None:
            self.close()
            env = dict(self.environment)
            for key in ("LAPLACE_OPERATOR_TOKEN", "LAPLACE_API_KEY", "LAPLACE_VERIFICATION_TOKEN"):
                env.pop(key, None)
            env["PGOPTIONS"] = (env.get("PGOPTIONS", "") + " -c default_transaction_read_only=on"
                                f" -c statement_timeout={self.seconds * 1000}")
            self.proc = subprocess.Popen([str(self.binary), "mcp"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, env=env)
            self.rpc("initialize", dict(protocolVersion="2025-03-26", capabilities={},
                     clientInfo=dict(name="laplace-query-contracts", version="1")))
        self.sequence += 1
        timer = threading.Timer(self.seconds + 20, self.proc.kill)
        timer.start()
        try:
            packet = dict(jsonrpc="2.0", id=self.sequence, method=method, params=params)
            self.proc.stdin.write((json.dumps(packet) + "\n").encode())
            self.proc.stdin.flush()
            data = self.proc.stdout.readline()
            if not data:
                raise RuntimeError("native deadline" if not timer.is_alive() else "native transport closed")
            reply = json.loads(data)
            if reply.get("id") != self.sequence or "error" in reply:
                raise RuntimeError("native RPC failure")
            return reply["result"]
        except (OSError, RuntimeError, ValueError, KeyError):
            self.close()
            raise
        finally:
            timer.cancel()
            timer.join()

    def call(self, name, args):
        result = self.rpc("tools/call", dict(name=name, arguments=args))
        if result.get("isError"):
            raise RuntimeError("native tool error")
        return json.loads(result["content"][0]["text"])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Hosted:
    def __init__(self, origin, seconds, operator):
        uri = urllib.parse.urlsplit(origin)
        if (not uri.hostname or uri.username is not None or uri.path or uri.query or uri.fragment or
                not (uri.scheme == "https" or (uri.scheme == "http" and uri.hostname in ("localhost", "::1", "127.0.0.1")))):
            raise ValueError("Use a trusted HTTPS origin or loopback.")
        self.endpoint = origin + "/v1/op"
        self.opener = urllib.request.build_opener(NoRedirect)
        self.seconds = seconds
        credential = sys.stdin.readline().strip()
        if not credential or not credential.isascii() or not credential.isprintable():
            raise ValueError("Supply one credential on stdin.")
        self.headers = ({"X-Laplace-Operator-Token": credential} if operator
                        else {"Authorization": "Bearer " + credential})
        request = urllib.request.Request(origin + "/v1/ops/catalog", headers=self.headers)
        with self.opener.open(request, timeout=self.seconds) as response:
            catalog = json.load(response)
        if catalog.get("object") != "op.catalog" or catalog.get("truncated_at") is not None:
            raise RuntimeError("Hosted catalog unavailable or truncated.")
        self.names = {(op["name"], op["args"]): [p["name"] for p in op["parameters"]]
                      for op in catalog["operations"] if not op["writable"]}

    def call(self, meta, case):
        name = meta["name"]
        names = self.names.get((name, meta["parameters"]), [])
        if (name, meta["parameters"]) not in self.names or len(set(names)) != len(names) or not all(names):
            raise RuntimeError("Hosted declaration differs.")
        args = dict(zip(names, case["args"], strict=True))
        data = dict(name=name, args=args, max_rows=case["max_rows"], timeout_seconds=self.seconds)
        request = urllib.request.Request(self.endpoint, json.dumps(data).encode(),
            {"Content-Type": "application/json", **self.headers})
        try:
            with self.opener.open(request, timeout=self.seconds + 20) as response:
                value = json.load(response)
                if value.get("object") != "op.result" or value.get("name") != name:
                    raise RuntimeError("unexpected operation result")
                return response.status, value
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, {}


class TestHost:
    def __init__(self, cases, seconds, environment):
        if not os.environ.get("LAPLACE_TEST_READONLY_DB"):
            raise ValueError("Select the matching populated database with LAPLACE_TEST_READONLY_DB.")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cases.json"
            path.write_text(json.dumps([dict(case, parameters=meta["parameters"], name=meta["name"], seconds=seconds)
                                        for case, meta in cases]), encoding="utf-8")
            script = Path(__file__).resolve().parents[1] / "tests/workload-identity.py"
            child = dict(environment, LAPLACE_TEST_OPERATION_CASES=str(path),
                         LAPLACE_TEST_READONLY_DB=os.environ["LAPLACE_TEST_READONLY_DB"])
            if os.environ.get("LAPLACE_TEST_CODE_QUERY"):
                child["LAPLACE_TEST_CODE_QUERY"] = os.environ["LAPLACE_TEST_CODE_QUERY"]
            subprocess.run([sys.executable, str(script), "--api"], check=True, stdout=sys.stderr, env=child)
            rows = [json.loads(line) for line in path.with_suffix(".json.results").read_text(encoding="utf-8").splitlines()]
            self.results = {r["signature"]: (r["status"], r["result"]) for r in rows}
            if len(rows) != len(cases) or set(self.results) != {case["signature"] for case, _ in cases}:
                raise RuntimeError("Incomplete managed read replay.")

    def call(self, meta, case):
        return self.results.pop(case["signature"])


def normalize(value):
    if isinstance(value, dict):
        if set(value) == {"hi", "lo"} and all(type(n) is int and 0 <= n < 2**64 for n in value.values()):
            return "".join(value[k].to_bytes(8, "little").hex() for k in ("hi", "lo"))
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    if isinstance(value, str):
        if re.fullmatch(r"\\x[0-9a-fA-F]+", value):
            return value[2:].lower()
        if value.startswith(("[", "{")):
            try:
                return normalize(json.loads(value))
            except ValueError:
                pass
    return value


def canonical(row):
    if isinstance(row.get("binding_claims"), list):
        row = dict(row, binding_claims=[
            base64.b64decode(x, validate=True).hex() if isinstance(x, str) and
            re.fullmatch(r"[a-zA-Z0-9+/]{22}==", x) else x for x in row["binding_claims"]])
    return normalize({"value": next(iter(row.values()))} if len(row) == 1 else row)


def compare(left, right):
    if left == right:
        return "same rows"
    a, b = ([canonical(row) for row in rows] for rows in (left, right))
    if a == b:
        return "encoding or scalar field"
    def counts(rows):
        return collections.Counter(json.dumps(v, sort_keys=True) for v in rows)
    return "order differs" if counts(a) == counts(b) else "values differ"


def probe(client, hosted, case, meta):
    result = dict(signature=case["signature"])
    start = time.monotonic()
    try:
        native = client.call("op", case)
        if native.get("signature") != case["signature"]:
            raise RuntimeError("unexpected native signature")
        result.update(native_rows=len(native["rows"]), truncated=native.get("truncated"))
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        result["native_error"] = str(error) if type(error) is RuntimeError else type(error).__name__
        native = None
    result["native_ms"] = round(1000 * (time.monotonic() - start), 2)
    if not hosted:
        return result
    start = time.monotonic()
    try:
        status, body = hosted.call(meta, case)
        result["http"] = status
        if status == 200:
            result.update(managed_rows=len(body["rows"]), truncated_at=body.get("truncated_at"))
            if native:
                result["comparison"] = compare(native["rows"], body["rows"])
                if result["comparison"] == "values differ":
                    result["different_fields"] = sorted({
                        key for a, b in zip(native["rows"], body["rows"])
                        for key in a.keys() | b.keys() if normalize(a.get(key)) != normalize(b.get(key))
                    })
                if bool(native["truncated"]) != (body.get("truncated_at") is not None):
                    result["issue"] = "truncation differs"
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        result["managed_error"] = type(error).__name__
    if isinstance(hosted, Hosted):
        result["managed_ms"] = round(1000 * (time.monotonic() - start), 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--mcp", type=Path)
    runtime.add_argument("--profile", type=Path, help="Installed modular client declaration")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--origin")
    target.add_argument("--test-host", action="store_true")
    parser.add_argument("--operator", action="store_true", help="Use the operator header instead of bearer authentication")
    parser.add_argument("--seconds", type=int, default=30, help="Observation window for native SQL")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--name", action="append", help="Run only these operation names")
    selection.add_argument("--signature", action="append", help="Run only these exact signatures (including overload types)")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("Observation window must be positive.")
    cases = json.loads(Path(__file__).with_name("query-cases.json").read_text(encoding="utf-8"))
    if args.profile:
        launcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "installation/client.py"))
        executable, values, info = launcher["selected"](args.profile.resolve(strict=True))
        binary = executable.with_name("lpm.exe" if os.name == "nt" else "lpm")
        print(f"Native target {info['database_host']}/{info['database']} via {binary}", file=sys.stderr)
        client = Native(binary.resolve(strict=True), args.seconds, launcher["process_environment"](values))
    else:
        client = Native(args.mcp.resolve(strict=True), args.seconds)
    if args.operator and not args.origin:
        parser.error("--operator requires --origin")
    hosted = Hosted(args.origin, args.seconds, args.operator) if args.origin else None
    failed = False
    try:
        api = client.call("api", {})
        if api.get("read_only") is not True:
            raise RuntimeError("Installed client did not attest a read-only catalog.")
        catalog = {m["signature"]: m for m in api["operations"]}
        requested = {case["signature"] for case in cases}
        if len(requested) != len(cases) or len(catalog) != len(api["operations"]):
            raise RuntimeError("Duplicate signature.")
        for sig in sorted(requested.symmetric_difference(catalog)):
            print(json.dumps(dict(signature=sig, issue="uncovered" if sig in catalog else "removed")))
            failed = True
        matched = set()
        selected = []
        for case in cases:
            meta = catalog.get(case["signature"])
            if (not meta or (args.name and meta["name"] not in args.name)
                    or (args.signature and case["signature"] not in args.signature)):
                continue
            matched.add(meta["name"])
            if len(case["args"]) != meta["arity"] or not case["signature"].startswith(meta["name"] + "("):
                raise RuntimeError("Read contract changed.")
            selected.append((case, meta))
        if args.name and set(args.name) != matched:
            raise ValueError("Requested name missing from reviewed cases.")
        if args.signature and set(args.signature) != {case["signature"] for case, _ in selected}:
            raise ValueError("Requested signature missing from reviewed cases.")
        if args.test_host:
            hosted = TestHost(selected, args.seconds, client.environment)
        for case, meta in selected:
            row = probe(client, hosted, case, meta)
            print(json.dumps(row), flush=True)
            if ("native_error" in row or "issue" in row or "managed_error" in row or (hosted and row.get("http") != 200)
                    or row.get("comparison") in ("order differs", "values differ")):
                failed = True
    finally:
        client.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
