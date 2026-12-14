"""Compare the installed native read catalog with the hosted named-operation API.

Use an enrolled lpm executable with its normal runtime environment. For a paired
run, specify the trusted API origin and pipe the installation operator credential
on stdin. No keys are created. Output is JSON Lines without row payloads.
Cases are addressed by signature. New or removed contracts require review.
"""
import argparse
import base64
import collections
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class Native:
    def __init__(self, binary, seconds):
        self.binary = binary
        self.seconds = seconds
        self.proc = None
        self.sequence = 0

    def close(self):
        if self.proc:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
            self.proc = None

    def rpc(self, method, params):
        if not self.proc or self.proc.poll() is not None:
            self.close()
            env = dict(os.environ)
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
        finally:
            timer.cancel()

    def call(self, name, args):
        result = self.rpc("tools/call", dict(name=name, arguments=args))
        if result.get("isError"):
            raise RuntimeError("native tool error")
        return json.loads(result["content"][0]["text"])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Hosted:
    def __init__(self, origin, seconds):
        uri = urllib.parse.urlsplit(origin)
        if (not uri.hostname or uri.username is not None or uri.path or uri.query or uri.fragment or
                not (uri.scheme == "https" or (uri.scheme == "http" and uri.hostname in ("localhost", "::1", "127.0.0.1")))):
            raise ValueError("Use a trusted HTTPS origin or loopback.")
        self.endpoint = origin + "/v1/op"
        self.opener = urllib.request.build_opener(NoRedirect)
        self.seconds = seconds
        self.operator = sys.stdin.readline().strip()
        if not self.operator or not self.operator.isascii() or not self.operator.isprintable():
            raise ValueError("Supply one operator credential on stdin.")

    def call(self, name, args, limit):
        request = urllib.request.Request(self.endpoint, json.dumps(dict(name=name, args=args, max_rows=limit)).encode(),
            {"Content-Type": "application/json", "X-Laplace-Operator-Token": self.operator})
        try:
            with self.opener.open(request, timeout=self.seconds + 20) as response:
                value = json.load(response)
                if value.get("object") != "op.result" or value.get("name") != name:
                    raise RuntimeError("unexpected operation result")
                return response.status, value
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, {}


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
    # The current read signatures have only scalar and array parameters. If a
    # future default contains a comma, require reviewed binding before calling.
    fields = [part for part in meta["parameters"].split(", ") if part and not part.startswith("OUT ")]
    names = [part.split()[0] for part in fields]
    if len(names) != len(case["args"]) or any(" " not in field for field in fields) or len(set(names)) != len(names):
        result["managed"] = "no unambiguous named binding"
        return result
    start = time.monotonic()
    try:
        status, body = hosted.call(meta["name"], dict(zip(names, case["args"])), case["max_rows"])
        result["http"] = status
        if status == 200:
            result.update(managed_rows=len(body["rows"]), truncated_at=body.get("truncated_at"))
            if native:
                result["comparison"] = compare(native["rows"], body["rows"])
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        result["managed_error"] = type(error).__name__
    result["managed_ms"] = round(1000 * (time.monotonic() - start), 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mcp", type=Path, required=True)
    parser.add_argument("--origin")
    parser.add_argument("--seconds", type=int, default=30, help="Observation window for native SQL")
    parser.add_argument("--name", action="append", help="Run only these operation names")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("Observation window must be positive.")
    cases = json.loads(Path(__file__).with_name("query-cases.json").read_text(encoding="utf-8"))
    client = Native(args.mcp.resolve(strict=True), args.seconds)
    hosted = Hosted(args.origin, args.seconds) if args.origin else None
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
        if hosted:
            status, listing = hosted.call("ops.api", {}, 10000)
            if status != 200 or listing.get("truncated_at") is not None:
                raise RuntimeError("Hosted catalog unavailable or truncated.")
            installed = {(r["name"], r["args"]) for r in listing["rows"]}
        matched = set()
        for case in cases:
            meta = catalog.get(case["signature"])
            if not meta or (args.name and meta["name"] not in args.name):
                continue
            matched.add(meta["name"])
            if len(case["args"]) != meta["arity"] or not case["signature"].startswith(meta["name"] + "("):
                raise RuntimeError("Read contract changed.")
            if hosted and (meta["name"], meta["parameters"]) not in installed:
                print(json.dumps(dict(signature=case["signature"], issue="hosted declaration differs")))
                failed = True
                continue
            row = probe(client, hosted, case, meta)
            print(json.dumps(row), flush=True)
            if ("native_error" in row or (hosted and row.get("http") != 200)
                    or row.get("comparison") in ("order differs", "values differ")):
                failed = True
        if args.name and set(args.name) != matched:
            raise ValueError("Requested name missing from reviewed cases.")
    finally:
        client.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
