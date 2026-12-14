"""Isolated real OpenBao issuer. Never use the machine login, policy or secret store."""
import contextlib
import urllib.request
import ssl
import datetime as dt
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time


@contextlib.contextmanager
def issuer(directory):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = "127.0.0.1:" + str(listener.getsockname()[1])
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VAULT_", "BAO_", "LAPLACE_"))}
    token = secrets.token_hex(32)
    env.update(BAO_ADDR="https://" + address, BAO_DEV_ROOT_TOKEN_ID=token, BAO_TOKEN=token,
               HOME=str(directory), USERPROFILE=str(directory))
    process = subprocess.Popen(["bao", "server", "-dev", "-dev-no-store-token", "-dev-tls",
                                "-dev-tls-cert-dir=" + str(directory), "-dev-listen-address=" + address],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError("Isolated OpenBao exited during startup.")
            ca = list(directory.glob("*-ca.pem"))
            if ca:
                env["BAO_CACERT"] = str(ca[0])
                if subprocess.run(["bao", "status"], env=env, capture_output=True).returncode == 0:
                    break
            time.sleep(.1)
        else:
            raise RuntimeError("No local OpenBao TLS listener.")
        yield env
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=15)


def exercise(directory, env):
    def run(*cmd, data=None, session=env):
        p = subprocess.run(cmd, capture_output=True, env=session, text=True, input=data, timeout=45)
        if p.returncode:
            raise RuntimeError("Failed " + str(cmd[0:3]) + " " + p.stderr.replace(env["BAO_TOKEN"], "[redacted]"))
        return p.stdout

    run("bao", "auth", "enable", "approle")
    run("bao", "write", "identity/oidc/config", "issuer=" + env["BAO_ADDR"])
    run("bao", "write", "auth/approle/role/fixture", "token_ttl=10m")
    credentials = dict(role_id=run("bao", "read", "-field=role_id", "auth/approle/role/fixture/role-id").strip(),
                       secret_id=run("bao", "write", "-f", "-field=secret_id", "auth/approle/role/fixture/secret-id").strip())

    def login():
        auth = json.loads(run("bao", "write", "-format=json", "auth/approle/login", "-",
                              data=json.dumps(credentials)))["auth"]
        return dict(env, BAO_TOKEN=auth["client_token"]), auth["entity_id"]

    session, subject = login()
    run("bao", "token", "revoke", "-self", session=session)
    policy = directory / "workloads.json"
    script = Path(__file__).resolve().parents[1] / "secrets" / "workload-identity.py"
    cli = (sys.executable, str(script), "--policy", str(policy))
    enroll = ("--environment", "test", "--approle", "fixture", "--workspace", "deployment-verification",
              "--scope", "runtime.read", "--scope", "explore.read", "--scope", "mcp.read", "--owner", "tests",
              "--expires", (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat())
    if os.environ.get("LAPLACE_TEST_OPERATION_CASES"):
        enroll += ("--scope", "substrate.read")
    run(*cli, *enroll)
    initial = policy.read_bytes()
    run(*cli, *enroll)
    assert policy.read_bytes() == initial
    config = json.loads(initial)
    grant = config["grants"][0]
    assert grant["subject"] == subject
    session, _ = login()
    assertion = run("bao", "read", "-field=token", "identity/oidc/token/" + config["role"], session=session)
    run("bao", "token", "revoke", "-self", session=session)
    assert assertion.count(".") == 2
    header, payload, _ = assertion.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "==="))
    assert claims["iss"] == config["issuer"]
    assert claims["sub"] == subject and claims["aud"] in (config["audience"], [config["audience"]])
    assert claims["laplace_environment"] == "test" and claims["laplace_role"] == config["role"]
    assert 0 < claims["exp"] - claims["iat"] <= 600
    if "--api" in sys.argv:
        api = Path(__file__).resolve().parents[2] / "Laplace/app/Laplace.Endpoints.OpenAICompat.Tests"
        # Only the signed assertion, public policy and discovery keys enter the service test.
        tls = ssl.create_default_context(cafile=env["BAO_CACERT"])
        with urllib.request.urlopen(config["issuer"] + "/.well-known/openid-configuration", context=tls, timeout=5) as r:
            metadata = json.load(r)
        assert metadata["issuer"] == config["issuer"]
        assert metadata["jwks_uri"].startswith(config["issuer"] + "/")
        with urllib.request.urlopen(metadata["jwks_uri"], context=tls, timeout=5) as r:
            jwks = json.load(r)
        key_id = json.loads(base64.urlsafe_b64decode(header + "==="))["kid"]
        assert any(key["kid"] == key_id for key in jwks["keys"])
        keys = json.dumps(jwks)
        child = dict(os.environ, LAPLACE_TEST_ASSERTION=assertion.strip(), LAPLACE_TEST_JWKS=keys,
                     LAPLACE_TEST_POLICY=str(policy))
        if child.get("LAPLACE_TEST_READONLY_DB"):
            print("Checking populated database counts, storage proof and decomposition in a read-only session.")
        subprocess.run(["dotnet", "test", str(api), "--no-build", "-c", "Release",
                        "--filter", "FullyQualifiedName~WorkloadIdentityTests.OpenBao"], env=child, check=True)
    run(*cli, "--revoke", grant["principalId"])
    assert not json.loads(policy.read_text())["grants"][0]["enabled"]
    if subprocess.run([*cli, *enroll], capture_output=True, env=env).returncode == 0:
        raise AssertionError("Disabled grant revived by reconciliation.")
    print("Verified AppRole identity, scoped token, stable re-enrollment and grant withdrawal.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        with issuer(Path(temp)) as process_env:
            exercise(Path(temp), process_env)
