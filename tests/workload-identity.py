"""Isolated local RSA-2048 workload identity test. Never uses any site policy or secret store."""
import base64
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64url(value: int) -> str:
    length = (value.bit_length() + 7) // 8
    return _b64url(value.to_bytes(length, "big"))


def _generate_and_sign_python(directory: Path, build_claims):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = private_key.public_key().public_numbers()
    kid = uuid.uuid4().hex
    jwk = {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": _int_b64url(pub.n),
        "e": _int_b64url(pub.e),
    }
    jwk_path = directory / "verifier.pub.json"
    jwk_path.write_text(json.dumps(jwk, indent=2) + "\n", encoding="utf-8")

    def sign(claims: dict) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": kid}
        signing_input = (
            _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
            + "."
            + _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        )
        sig = private_key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return signing_input + "." + _b64url(sig)

    return jwk, jwk_path, sign


def _generate_and_sign_pwsh(directory: Path):
    pwsh = shutil.which("pwsh")
    if not pwsh:
        raise RuntimeError("Neither Python cryptography nor pwsh is available to generate RSA-2048 test keys.")
    kid = uuid.uuid4().hex
    pem_path = directory / "verifier.pem"
    jwk_path = directory / "verifier.pub.json"
    gen = (
        "$rsa=[Security.Cryptography.RSA]::Create(2048);"
        "try{"
        "$p=$rsa.ExportParameters($false);"
        "function u($b){[Convert]::ToBase64String($b).TrimEnd('=').Replace('+','-').Replace('/','_')};"
        "$j=[ordered]@{kty='RSA';use='sig';alg='RS256';kid=$env:TEST_KID;n=(u $p.Modulus);e=(u $p.Exponent)};"
        "[IO.File]::WriteAllText($env:TEST_PEM,$rsa.ExportPkcs8PrivateKeyPem());"
        "[IO.File]::WriteAllText($env:TEST_JWK,($j|ConvertTo-Json -Depth 4)+[Environment]::NewLine)"
        "}finally{$rsa.Dispose()}"
    )
    subprocess.run(
        [pwsh, "-NoProfile", "-Command", gen],
        env={**os.environ, "TEST_KID": kid, "TEST_PEM": str(pem_path), "TEST_JWK": str(jwk_path)},
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    jwk = json.loads(jwk_path.read_text(encoding="utf-8"))

    def sign(claims: dict) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": kid}
        signing_input = (
            _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
            + "."
            + _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        )
        cmd = (
            "$rsa=[Security.Cryptography.RSA]::Create();"
            "try{"
            "$rsa.ImportFromPem([IO.File]::ReadAllText($env:TEST_PEM));"
            "$s=$rsa.SignData([Text.Encoding]::ASCII.GetBytes($env:TEST_INPUT),"
            "[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1);"
            "[Console]::Write([Convert]::ToBase64String($s).TrimEnd('=').Replace('+','-').Replace('/','_'))"
            "}finally{$rsa.Dispose()}"
        )
        sig = subprocess.check_output(
            [pwsh, "-NoProfile", "-Command", cmd],
            env={**os.environ, "TEST_PEM": str(pem_path), "TEST_INPUT": signing_input},
            text=True,
            timeout=30,
        ).strip()
        return signing_input + "." + sig

    return jwk, jwk_path, sign


def make_signer(directory: Path):
    try:
        return _generate_and_sign_python(directory, None)
    except ImportError:
        return _generate_and_sign_pwsh(directory)


def exercise(directory: Path):
    def run(*cmd):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if p.returncode:
            raise RuntimeError(f"Failed {cmd[:3]}: {p.stderr or p.stdout}")
        return p.stdout

    jwk, jwk_path, sign = make_signer(directory)
    policy = directory / "workloads.json"
    script = Path(__file__).resolve().parents[1] / "secrets" / "enroll-delivery.py"
    cli = (sys.executable, str(script), "--local-policy", str(policy))
    expiry = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat()
    enroll = (
        "--environment", "test",
        "--public-key", str(jwk_path),
        "--workspace", "deployment-verification",
        "--owner", "tests",
        "--scope", "runtime.read",
        "--scope", "explore.read",
        "--scope", "mcp.read",
        "--expires", expiry,
    )
    if os.environ.get("LAPLACE_TEST_OPERATION_CASES"):
        enroll += ("--scope", "substrate.read")

    run(*cli, *enroll)
    initial = policy.read_bytes()
    run(*cli, *enroll)
    assert policy.read_bytes() == initial

    config = json.loads(initial)
    grant = config["grants"][0]
    assert config["issuer"] == "urn:laplace:local:test"
    assert config["audience"] == "urn:laplace:test:verification"
    assert config["role"] == "laplace-test-verify"
    assert config["signingKey"]["kid"] == jwk["kid"]

    now = int(time.time())
    claims = {
        "iss": config["issuer"],
        "aud": config["audience"],
        "sub": grant["subject"],
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "jti": str(uuid.uuid4()),
        "laplace_environment": "test",
        "laplace_role": config["role"],
    }
    assertion = sign(claims)
    assert assertion.count(".") == 2
    header_b64, payload_b64, _ = assertion.split(".")
    decoded_header = json.loads(base64.urlsafe_b64decode(header_b64 + "==="))
    decoded_claims = json.loads(base64.urlsafe_b64decode(payload_b64 + "==="))
    assert decoded_header["kid"] == jwk["kid"]
    assert decoded_claims["iss"] == config["issuer"]
    assert decoded_claims["sub"] == grant["subject"]
    assert decoded_claims["aud"] == config["audience"]
    assert decoded_claims["laplace_environment"] == "test"
    assert decoded_claims["laplace_role"] == config["role"]
    assert 0 < decoded_claims["exp"] - decoded_claims["iat"] <= 600

    if "--api" in sys.argv or "--solution" in sys.argv:
        api = Path(__file__).resolve().parents[2] / "Laplace/app/Laplace.Endpoints.OpenAICompat.Tests"
        child = dict(os.environ, LAPLACE_TEST_ASSERTION=assertion, LAPLACE_TEST_POLICY=str(policy))
        if child.get("LAPLACE_TEST_READONLY_DB"):
            print("Checking populated database counts, storage proof and decomposition in a read-only session.")
        if "--solution" in sys.argv:
            target = Path(sys.argv[sys.argv.index("--solution") + 1]).resolve(strict=True)
            if target.name != "Laplace.slnx":
                raise ValueError("Expected the Laplace solution.")
            options = ["--no-restore", "-p:Platform=Any CPU"]
        else:
            target = api
            options = ["--filter", "FullyQualifiedName~WorkloadIdentityTests.SignedLocalAssertionThroughHttp"]
        subprocess.run(["dotnet", "test", str(target), "--no-build", "-c", "Release", *options],
                       env=child, check=True)

    run(*cli, "--revoke", grant["principalId"])
    assert not json.loads(policy.read_text(encoding="utf-8"))["grants"][0]["enabled"]
    if subprocess.run([*cli, *enroll], capture_output=True).returncode == 0:
        raise AssertionError("Disabled grant revived by reconciliation.")
    run(*cli, *enroll, "--reactivate")
    assert json.loads(policy.read_text(encoding="utf-8"))["grants"][0]["enabled"]
    print("Verified local RSA-2048 identity, scoped token, stable re-enrollment, grant withdrawal, and explicit reactivation.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        exercise(Path(temp))
