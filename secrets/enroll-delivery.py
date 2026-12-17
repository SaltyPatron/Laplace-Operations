"""Manage verifier workload grants for GitHub Actions OIDC delivery and local RSA-signed verification."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import uuid


GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
ALLOWED_SCOPES = ("runtime.read", "explore.read", "mcp.read", "substrate.read")
SITES = {
    "staging": ("hart-server", "/repos/installation/laplace/workloads.json"),
    "production": ("hart-prod", "/etc/laplace/workloads.json"),
}
DELIVERY_REPO = {
    "repository": "SaltyPatron/Laplace",
    "repositoryId": "1246058537",
    "repositoryOwnerId": "259472962",
}

# Only public identifiers and grants cross SSH. The installation administrator
# owns the policy directory, independently of the runner and API accounts.
INSTALL = """
import json, os, pathlib, socket, sys, tempfile
host, target = sys.argv[1:]
if socket.gethostname().split('.')[0] != host:
    raise SystemExit('Unexpected installation host')
path = pathlib.Path(target)
for parent in reversed(path.parents):
    parent.mkdir(mode=0o755, exist_ok=True)
    st = parent.lstat()
    if parent.is_symlink() or st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
        raise SystemExit(f'Unprotected installation directory: {parent}')
if path.is_symlink() or (path.exists() and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022)):
    raise SystemExit('Unprotected verifier policy')
previous = path.read_text() if path.exists() else ''
change = json.load(sys.stdin)
if change:
    if previous != change['before']:
        raise SystemExit('Policy changed during enrollment')
    if previous != change['after']:
        fd, name = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(change['after'])
            os.chmod(name, 0o644)
            os.replace(name, path)
        finally:
            pathlib.Path(name).unlink(missing_ok=True)
    previous = path.read_text()
print(json.dumps(previous))
"""


def _parse_expiry(raw):
    value = dt.datetime.fromisoformat(raw) if isinstance(raw, str) else raw
    if value.tzinfo is None:
        raise ValueError("Grant expiration must include a UTC timezone offset")
    utc = value.astimezone(dt.timezone.utc)
    if utc <= dt.datetime.now(dt.timezone.utc):
        raise ValueError("Grant expiration must be in the future")
    return utc.isoformat()


def _validate_identifier(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", value):
        raise ValueError(f"Invalid {label}")
    return value


def _validate_signing_key(jwk):
    if not isinstance(jwk, dict):
        raise ValueError("Public signing key must be a JSON object")
    if (jwk.get("kty") != "RSA" or jwk.get("use") != "sig" or jwk.get("alg") != "RS256" or
            not isinstance(jwk.get("kid"), str) or not jwk["kid"] or
            not isinstance(jwk.get("n"), str) or len(jwk["n"]) < 300 or
            not isinstance(jwk.get("e"), str) or not jwk["e"]):
        raise ValueError("Public signing key must be an RS256 RSA-2048+ JWK with kid, n, and e")
    return {k: jwk[k] for k in ("alg", "e", "kid", "kty", "n", "use")}


def _atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".workloads-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(name, 0o644)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def remote_policy(site, change=None, *, github=False):
    host, target = SITES[site]
    if github:
        target = target.removesuffix(".json") + ".github.json"
    command = ["python3", "-B", "-c", INSTALL, host, target]
    if site == "production":
        command = ["sudo", "-n", *command]
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, shlex.join(command)],
        input=json.dumps(change), text=True, stdout=subprocess.PIPE, timeout=30)
    if result.returncode:
        raise SystemExit(f"Policy installation failed on {host}")
    return json.loads(result.stdout)


def reconcile_policy(previous_text, *, environment, issuer, owner, workspace, purpose,
                     scopes, expires_at, reactivate=False, signing_key=None, subject=None):
    _validate_identifier(environment, "environment")
    _validate_identifier(workspace, "workspace")
    if not owner or not owner.strip() or not purpose or not purpose.strip():
        raise ValueError("Owner and purpose are required")
    ordered_scopes = list(dict.fromkeys(scopes))
    if not ordered_scopes or any(s not in ALLOWED_SCOPES for s in ordered_scopes):
        raise ValueError("Invalid scope selection")
    expiry = _parse_expiry(expires_at)
    expected_audience = f"urn:laplace:{environment}:verification"
    expected_role = f"laplace-{environment}-verify"
    key_obj = _validate_signing_key(signing_key) if signing_key is not None else None

    if previous_text:
        doc = json.loads(previous_text)
        if (doc.get("environment") != environment or doc.get("role") != expected_role or
                doc.get("audience") != expected_audience):
            raise ValueError("Existing policy belongs to a different environment")
        grants = list(doc.get("grants", []))
    else:
        grants = []

    matching = [g for g in grants if g.get("owner") == owner and g.get("workspace") == workspace
                and g.get("purpose") == purpose]
    if len(matching) > 1:
        raise ValueError("Multiple matching verification grants exist in policy")
    if matching:
        grant = matching[0]
        if grant.get("enabled") is not True and not reactivate:
            raise ValueError("Disabled grant cannot be revived without --reactivate")
        grant["scopes"] = ordered_scopes
        grant["expiresAt"] = expiry
        grant["enabled"] = True
        if subject is not None:
            grant["subject"] = str(uuid.UUID(subject))
    else:
        grants.append({
            "enabled": True,
            "expiresAt": expiry,
            "owner": owner,
            "principalId": str(uuid.uuid4()),
            "purpose": purpose,
            "scopes": ordered_scopes,
            "subject": str(uuid.UUID(subject)) if subject is not None else str(uuid.uuid4()),
            "workspace": workspace,
        })

    result = {
        "audience": expected_audience,
        "environment": environment,
        "grants": grants,
        "issuer": issuer,
        "role": expected_role,
    }
    if key_obj is not None:
        result["signingKey"] = key_obj
    return json.dumps(result, indent=2, sort_keys=True) + "\n"


def revoke_grant(previous_text, principal_id):
    if not previous_text:
        raise ValueError("Workload policy does not exist")
    target = str(uuid.UUID(principal_id))
    doc = json.loads(previous_text)
    found = False
    for grant in doc.get("grants", []):
        if grant.get("principalId") == target:
            grant["enabled"] = False
            found = True
    if not found:
        raise ValueError(f"Unknown verification principal: {target}")
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def write_github_binding(site, source_doc):
    grants = [g for g in source_doc["grants"] if g["owner"] == "Laplace-Operations"
              and g["workspace"] == "deployment-verification" and g["purpose"] == "deployment verification"
              and g["scopes"] == ["runtime.read"]]
    if len(grants) != 1 or grants[0]["enabled"] is not True or (
            dt.datetime.fromisoformat(grants[0]["expiresAt"]) <= dt.datetime.now(dt.timezone.utc)):
        raise ValueError("One active delivery principal is required")
    binding = dict(environment=site, principalId=str(uuid.UUID(grants[0]["principalId"])), **DELIVERY_REPO)
    before = remote_policy(site, github=True)
    if before and json.loads(before) != binding:
        raise ValueError("A different GitHub delivery binding already exists")
    expected = json.dumps(binding, indent=2) + "\n"
    if remote_policy(site, dict(before=before, after=expected), github=True) != expected:
        raise RuntimeError("Installed GitHub binding differs")
    return "unchanged" if before == expected else "installed"


def bind_github(site):
    # Ensure the protected policy selects GitHub Actions OIDC directly while
    # preserving the existing principalId, subject, and active grant.
    before_policy = remote_policy(site)
    if not before_policy:
        raise ValueError(f"No workload policy installed on {site}; enroll with --expires first")
    source = json.loads(before_policy)
    if (source["environment"] != site or source["role"] != f"laplace-{site}-verify" or
            source["audience"] != f"urn:laplace:{site}:verification"):
        raise ValueError("Unexpected delivery policy")
    source["issuer"] = GITHUB_ISSUER
    source.pop("signingKey", None)
    after_policy = json.dumps(source, indent=2, sort_keys=True) + "\n"
    if after_policy != before_policy:
        if remote_policy(site, dict(before=before_policy, after=after_policy)) != after_policy:
            raise RuntimeError("Installed verifier policy differs")
        print(site, "policy issuer updated to GitHub OIDC")
    state = write_github_binding(site, source)
    print(site, "GitHub delivery binding read back", state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("site", nargs="?", choices=SITES)
    target.add_argument("--local-policy", type=Path, help="Manage a local RSA-signed verifier policy file directly")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--expires", type=dt.datetime.fromisoformat)
    action.add_argument("--revoke")
    action.add_argument("--bind-github", action="store_true",
                        help="Bind an enrolled delivery principal directly to GitHub Actions OIDC")
    parser.add_argument("--reactivate", action="store_true")
    parser.add_argument("--environment", help="Required with --local-policy when enrolling")
    parser.add_argument("--public-key", type=Path, help="Public RS256 JWK file for --local-policy")
    parser.add_argument("--workspace", default="deployment-verification")
    parser.add_argument("--owner", default="Laplace-Operations")
    parser.add_argument("--purpose", default="deployment verification")
    parser.add_argument("--scope", action="append", dest="scopes")
    parser.add_argument("--subject", help="Optional explicit subject UUID for local policy enrollment")
    args = parser.parse_args()
    if args.reactivate and not args.expires:
        parser.error("Reactivation requires a new grant expiry")

    if args.local_policy is not None:
        if args.bind_github:
            parser.error("--bind-github applies to staging or production sites")
        previous = args.local_policy.read_text(encoding="utf-8-sig") if args.local_policy.exists() else ""
        if args.revoke:
            expected = revoke_grant(previous, args.revoke)
        else:
            if not args.environment or not args.public_key:
                parser.error("--local-policy enrollment requires --environment and --public-key")
            jwk = json.loads(args.public_key.read_text(encoding="utf-8-sig"))
            expected = reconcile_policy(
                previous,
                environment=args.environment,
                issuer=f"urn:laplace:local:{args.environment}",
                owner=args.owner,
                workspace=args.workspace,
                purpose=args.purpose,
                scopes=args.scopes or ["runtime.read"],
                expires_at=args.expires,
                reactivate=args.reactivate,
                signing_key=jwk,
                subject=args.subject,
            )
        if previous != expected:
            _atomic_write(args.local_policy, expected)
        print(args.local_policy, "unchanged" if previous == expected else "updated")
        return

    if args.bind_github:
        bind_github(args.site)
        return

    previous = remote_policy(args.site)
    if args.revoke:
        expected = revoke_grant(previous, args.revoke)
    else:
        expected = reconcile_policy(
            previous,
            environment=args.site,
            issuer=GITHUB_ISSUER,
            owner="Laplace-Operations",
            workspace="deployment-verification",
            purpose="deployment verification",
            scopes=["runtime.read"],
            expires_at=args.expires,
            reactivate=args.reactivate,
        )
    if remote_policy(args.site, dict(before=previous, after=expected)) != expected:
        raise RuntimeError("Installed verifier grant differs")
    print(args.site, "policy read back", "unchanged" if previous == expected else "updated")
    if not args.revoke:
        state = write_github_binding(args.site, json.loads(expected))
        print(args.site, "GitHub delivery binding read back", state)


if __name__ == "__main__":
    main()
