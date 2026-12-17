# Deployment verification identities

Use a distinct workload policy for each installation and a unique environment name per target. The API re-reads its protected `workloads.json` policy on every authenticated request, including MCP session reuse. Store the policy outside the release directory and restrict writes to the installation administrator.

## GitHub delivery and installed verification

Staging and production use GitHub Actions OIDC (`https://token.actions.githubusercontent.com`) directly for delivery and installed verification. Both runners require Python with PyJWT and cryptography (`python3-jwt` and `python3-cryptography` on Ubuntu).

```sh
python3 secrets/enroll-delivery.py staging --bind-github
python3 secrets/enroll-delivery.py production --bind-github
```

To create or renew a delivery grant with a reviewed UTC expiration:

```sh
python3 secrets/enroll-delivery.py staging --expires "$EXPIRY"
python3 secrets/enroll-delivery.py production --expires "$EXPIRY"
```

The installer writes only public grant metadata to `/repos/installation/laplace/workloads.json` on staging and `/etc/laplace/workloads.json` on production, alongside `workloads.github.json` containing the immutable repository identifiers, environment, and principal ID. Repeating enrollment preserves the principal ID.

The runner verifies the short-lived GitHub signature and job claims before publication. The installed API checks the signature and claims independently: environment audience and subject, repository name and immutable IDs, self-hosted runner, `push` or `workflow_dispatch` on `main`, and the delivery or product operator workflow on `main`. Each API request rechecks the grant for `runtime.read` in `deployment-verification`. A disabled or expired grant denies access.

To disable a grant:

```sh
python3 secrets/enroll-delivery.py "$SITE" --revoke "$PRINCIPAL_ID"
```

Re-enrollment of a disabled principal requires `--reactivate` and a new `--expires` timestamp.

## Desktop and local RSA-signed verification

On Windows (`HART-DESKTOP`), development verification signs short-lived RS256 assertions locally using a user-bound DPAPI RSA-2048 private key under `%LOCALAPPDATA%\Laplace\credentials\<client>-verifier.dpapi`, paired with its public JWK embedded as `signingKey` inside `state/workloads.json` (`issuer: "urn:laplace:local:development"`).

Run `pwsh -File ./laplace.ps1 enroll-development` to initialize or verify the local verifier keypair and reconcile `state/workloads.json`. On Linux non-delivery hosts, point `LAPLACE_VERIFICATION_KEY_FILE` to a mode `0600` RSA private key PEM and enroll its matching public JWK via:

```sh
python3 secrets/enroll-delivery.py --local-policy "$POLICY" --environment "$SITE" \
  --public-key "$PUBLIC_JWK" --workspace deployment-verification --owner Laplace-Operations \
  --expires "$EXPIRY" --scope runtime.read
```

`runtime.read` covers substrate counts, the operation catalog, native storage proof, decomposition, and controller status. Add `explore.read` for installed browser inspection and `mcp.read` only for workloads calling hosted MCP read tools. `substrate.read` grants shared installed read operations across the substrate and is never required for routine delivery.

## Verification and withdrawal

The verifier mints a fresh signed assertion (maximum 10-minute lifetime) for each check. An explicit `LAPLACE_VERIFICATION_TOKEN` or `LAPLACE_API_KEY` selects that credential outside delivery; supplying both is an error, and delivery rejects both. Confirm the workload label and tenant through `/v1/auth/me` and check the principal ID, environment, scopes, and expiry in `/v1/access`.

To revoke a local grant immediately without restarting the API:

```sh
python3 secrets/enroll-delivery.py --local-policy "$POLICY" --revoke "$PRINCIPAL_ID"
```

## Isolated test without modifying site access

Build the API tests in Release, then run `python3 tests/workload-identity.py --api`. The test generates an ephemeral RSA-2048 keypair, writes a temporary `workloads.json` with its public JWK, mints a signed RS256 assertion, verifies enrollment and withdrawal, and exercises the assertion in an ASP.NET test host. Set `LAPLACE_TEST_READONLY_DB` to an authorized populated substrate connection and select its matching `LAPLACE_TIER0` for counts, storage proof, and decomposition.

To compare native MCP with the signed HTTP test host on that database, run `python3 acceptance/query_surface.py --profile "$CLIENT_JSON" --test-host` from Operations.
