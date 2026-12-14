"""Reconcile an installed API verifier grant for an OpenBao identity.

The policy path is the protected server configuration, outside the published tree.
The caller authenticates to bao as an authorized identity administrator. No AppRole
secret, operator token, application billing key or signing key enters the policy.
"""
import argparse
import base64
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.parse
import uuid


def bao(action, path, body=None, optional=False):
    command = ["bao", action, "-format=json", path]
    if body is not None:
        command.append("-")
    proc = subprocess.run(command, input=json.dumps(body) if body is not None else "",
                          text=True, capture_output=True, timeout=30)
    if proc.returncode:
        if optional and proc.returncode == 2 and "No value found" in proc.stderr:
            return None
        raise RuntimeError(f"OpenBao {action} {path} failed. Check the authenticated operator and ACLs.")
    return json.loads(proc.stdout).get("data") if proc.stdout.strip() else None


def save(path, policy):
    # Atomic replacement in a directory writable only by the policy administrator.
    data = json.dumps(policy, indent=2, sort_keys=True) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == data:
        return
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as output:
            output.write(data)
        # Public identifiers, no secrets. The API user needs read access only.
        if os.name == "posix":
            os.chmod(name, 0o644)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def delivery_entity(environment, audience):
    """A separate entity per environment. No runner secret or shared human login."""
    if environment not in ("staging", "production"):
        raise ValueError("Unknown delivery environment")
    mount = "laplace-delivery"
    issuer = "https://token.actions.githubusercontent.com"
    mounts = bao("read", "sys/auth")
    if mount + "/" not in mounts:
        bao("write", "sys/auth/" + mount, dict(type="jwt", description="Laplace release verification"))
        mounts = bao("read", "sys/auth")
    method = mounts[mount + "/"]
    if method["type"] != "jwt":
        raise ValueError("Incompatible delivery identity mount")
    config = f"auth/{mount}/config"
    expected = dict(oidc_discovery_url=issuer, bound_issuer=issuer, jwt_supported_algs=["RS256"])
    current = bao("read", config, optional=True)
    if not current:
        bao("write", config, expected)
        current = bao("read", config)
    if any(current.get(k) != v for k, v in expected.items()) or current.get("default_role"):
        raise ValueError("Delivery issuer configuration conflict")
    repo = "SaltyPatron/Laplace"
    claims = dict(repository=repo, repository_id="1246058537", repository_owner_id="259472962",
                  environment=environment, runner_environment="self-hosted", ref="refs/heads/main",
                  event_name=["push", "workflow_dispatch"],
                  workflow_ref=[f"{repo}/.github/workflows/{name}.yml@refs/heads/main"
                                for name in ("laplace", "product-operator")])
    path = f"auth/{mount}/role/{environment}"
    expected = dict(role_type="jwt", user_claim="environment", bound_claims=claims,
                    bound_claims_type="string", bound_audiences=[audience],
                    token_ttl=120, token_explicit_max_ttl=120)
    current = bao("read", path, optional=True)
    if not current:
        bao("write", path, expected)
        current = bao("read", path)
    if any(current.get(k) != v for k, v in expected.items()) or current.get("token_policies"):
        raise ValueError("Delivery job binding conflict")
    name = "laplace-delivery-" + environment
    entity = bao("read", "identity/entity/name/" + name, optional=True)
    if not entity:
        bao("write", "identity/entity", dict(name=name))
        entity = bao("read", "identity/entity/name/" + name)
    if entity.get("policies") or entity.get("disabled"):
        raise ValueError("Delivery identity is disabled or has additional direct policies")
    alias = dict(alias_name=environment, alias_mount_accessor=method["accessor"])
    if not entity.get("aliases"):
        bao("write", "identity/entity-alias", dict(name=environment, canonical_id=entity["id"],
                                                   mount_accessor=method["accessor"]))
    verified = bao("write", "identity/lookup/entity", alias)
    if not verified or verified["id"] != entity["id"] or len(verified["aliases"]) != 1:
        raise ValueError("Unexpected delivery entity mapping")
    return verified


def reconcile(args):
    path = args.policy
    if not path.is_absolute() or not path.parent.is_dir() or path.is_symlink():
        raise ValueError("Choose an absolute policy path in the protected installation directory.")
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if args.revoke:
        if not existing:
            raise ValueError("No installed policy.")
        grant = next((g for g in existing["grants"] if g["principalId"] == str(args.revoke)), None)
        if grant is None:
            raise ValueError("No such principal.")
        grant["enabled"] = False
        save(path, existing)
        return
    if not all((args.environment, args.approle or args.github_delivery, args.expires, args.owner, args.scope, args.workspace)):
        raise ValueError("Enrollment requires environment, identity, owner, workspace, scopes and expiry.")
    if not all(re.fullmatch(r"[A-Za-z0-9._-]{1,80}", s) for s in
               (args.environment, args.approle or "github", args.workspace)):
        raise ValueError("Invalid installation identifier.")
    if args.expires.tzinfo is None or args.expires <= dt.datetime.now(dt.timezone.utc):
        raise ValueError("Use a future offset-aware expiry.")
    address = os.environ["BAO_ADDR"].rstrip("/")
    uri = urllib.parse.urlsplit(address)
    if uri.scheme != "https" or not uri.hostname or uri.username or uri.path or uri.query or uri.fragment:
        raise ValueError("Set BAO_ADDR to the trusted HTTPS OpenBao origin.")
    if os.environ.get("BAO_SKIP_VERIFY"):
        raise ValueError("OpenBao certificate verification is required.")
    issuer = address + "/v1/identity/oidc"
    role = "laplace-" + args.environment + "-verify"
    audience = "urn:laplace:" + args.environment + ":verification"
    config = dict(issuer=issuer, environment=args.environment, role=role, audience=audience)
    if existing and any(existing.get(k) != v for k, v in config.items()):
        raise ValueError("Policy belongs to another issuer or installation.")
    grants = existing["grants"] if existing else []
    if args.github_delivery:
        if set(args.scope) != {"runtime.read"} or args.workspace != "deployment-verification":
            raise ValueError("Delivery is restricted to runtime.read in deployment-verification")
        entity = delivery_entity(args.environment, audience)
    else:
        role_id = bao("read", "auth/approle/role/" + args.approle + "/role-id")["role_id"]
        accessor = bao("read", "sys/auth")["approle/"]["accessor"]
        entity = bao("write", "identity/lookup/entity", dict(alias_name=role_id, alias_mount_accessor=accessor))
    if not entity:
        raise ValueError("The AppRole has not logged in yet.")
    subject = str(uuid.UUID(entity["id"]))
    old = next((g for g in grants if g["subject"] == subject), None)
    if old and not old["enabled"] and not args.reactivate:
        raise ValueError("Principal disabled. Reactivation must be explicit.")
    grant = dict(subject=subject, principalId=old["principalId"] if old else str(uuid.uuid4()),
                 workspace=args.workspace, owner=args.owner, purpose="deployment verification",
                 scopes=sorted(set(args.scope)), expiresAt=args.expires.isoformat(), enabled=True)
    key_path = "identity/oidc/key/" + role
    role_path = "identity/oidc/role/" + role
    key = bao("read", key_path, optional=True)
    if not key:
        bao("write", key_path, dict(algorithm="RS256", rotation_period="24h", verification_ttl="24h",
                                    allowed_client_ids=[audience]))
        key = bao("read", key_path)
    if key["algorithm"] != "RS256" or key["allowed_client_ids"] != [audience] or key["verification_ttl"] < 600:
        raise ValueError("Signing key policy conflict.")
    template = json.dumps(dict(laplace_environment=args.environment, laplace_role=role))
    current = bao("read", role_path, optional=True)
    if not current:
        bao("write", role_path, dict(key=role, client_id=audience, ttl="10m",
                                    template=base64.b64encode(template.encode()).decode()))
        current = bao("read", role_path)
    if (current["key"] != role or current["client_id"] != audience or current["ttl"] != 600 or
            json.loads(current["template"]) != json.loads(template)):
        raise ValueError("Workload issuer role conflict.")
    # A dedicated group per entity avoids replacing existing AppRole policies.
    name = role + "-" + subject
    acl = 'path "identity/oidc/token/' + role + '" { capabilities = ["read"] }'
    policy_path = "sys/policies/acl/" + name
    policy = bao("read", policy_path, optional=True)
    if not policy:
        bao("write", policy_path, {"policy": acl})
    if bao("read", policy_path)["policy"].strip() != acl:
        raise ValueError("Unexpected identity ACL.")
    group_path = "identity/group/name/" + name
    group = bao("read", group_path, optional=True)
    if not group:
        bao("write", group_path, dict(type="internal", policies=[name], member_entity_ids=[subject]))
        group = bao("read", group_path)
    if (group["policies"] != [name] or group["member_entity_ids"] != [subject] or
            group.get("member_group_ids") or group["type"] != "internal"):
        raise ValueError("Unexpected verifier group membership.")
    if old:
        grants[grants.index(old)] = grant
    else:
        grants.append(grant)
    save(path, dict(**config, grants=grants))
    print("Reconciled verifier principal", grant["principalId"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--environment")
    identity = parser.add_mutually_exclusive_group()
    identity.add_argument("--approle")
    identity.add_argument("--github-delivery", action="store_true")
    parser.add_argument("--workspace")
    parser.add_argument("--owner")
    parser.add_argument("--expires", type=dt.datetime.fromisoformat)
    parser.add_argument("--scope", action="append", choices=["runtime.read", "explore.read", "mcp.read", "substrate.read"])
    parser.add_argument("--revoke", type=uuid.UUID)
    parser.add_argument("--reactivate", action="store_true")
    reconcile(parser.parse_args())
