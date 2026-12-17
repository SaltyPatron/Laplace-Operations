# Deployment verification identities

Use a distinct OpenBao identity for each verification workload and a unique environment name for each installation. The API reads the workspace grant from its protected policy on each request, including MCP session reuse. Store the policy outside the release directory and restrict writes to the installation administrator.

## GitHub delivery and installed verification

Staging and production use GitHub Actions OIDC directly for delivery. From the installation administrator's checkout, bind each existing delivery principal once. Both runners need Python with PyJWT and its RSA support (`python3-jwt` and `python3-cryptography` on Ubuntu).

```sh
python3 secrets/enroll-delivery.py staging --bind-github
python3 secrets/enroll-delivery.py production --bind-github
```

The installer reads the existing protected `workloads.json` and writes the public repository identifiers, environment and principal ID beside it in `workloads.github.json`. It requires one enabled, unexpired delivery grant. Repeating the command checks the same binding. It leaves the grant, expiration and principal unchanged.

The runner verifies a short-lived GitHub signature and job claims before publication. The installed API checks the signature and claims independently. Both require the environment audience and subject, repository name and immutable IDs, a self-hosted runner, a push or manual dispatch on main, and the delivery or product operator workflow on main. Each API request rechecks the original grant for `runtime.read` in `deployment-verification`. A disabled or expired grant denies access. The direct path never exchanges the job token for a vault session. An invalid binding or token fails verification. Removing the binding withdraws direct trust and returns the runner to the enrolled OpenBao exchange.

### Existing grant enrollment and OpenBao exchange

From an authenticated OpenBao administrator session with installation SSH access, set `BAO_ADDR` to the installation HTTPS origin and `EXPIRY` to the approved UTC end of the grant. Confirm that the deployment-verification workspace is present on each target. Run these commands at enrollment and when renewing the grant.

```sh
python3 secrets/enroll-delivery.py staging --expires "$EXPIRY"
python3 secrets/enroll-delivery.py production --expires "$EXPIRY"
```

The installer binds each environment to its own OpenBao entity and GitHub OIDC audience. It checks the repository and owner IDs, main ref, workflow, environment, event and self-hosted runner claim. It installs only public grant data in `/repos/installation/laplace/workloads.json` on staging and `/etc/laplace/workloads.json` on production, then reads it back. The runner and API need read access. Repeating enrollment preserves the principal ID.

On hosts without the direct binding, delivery and the operator's installed verification job use their own GitHub identity to obtain a two-minute OpenBao login, request a signed ten-minute assertion and revoke the login. Only the assertion is passed to the installed client verifier. Both delivery modes reject a supplied API key or verification token. The installed readback checks API acceptance.

To disable a grant use `python3 secrets/enroll-delivery.py "$SITE" --revoke "$PRINCIPAL_ID"`. Re-enrollment of a disabled principal requires explicit reactivation.

## AppRole enrollment outside GitHub delivery

1. Choose an existing verification workspace. Check the selected deployment and its workspace registry before granting access. Enrollment does not create or check a billing account.
2. Enroll the AppRole using the site's existing credential mechanism and log in once so the identity alias exists. On Windows the client uses the enrolled development identity and DPAPI. On Linux use the verifier account's private AppRole file at `/etc/laplace/verification-approle.json` or set `LAPLACE_VERIFICATION_APPROLE` to its absolute path. Restrict it to the verifier account with mode 0600. The application server needs only the public policy.
3. From the authorized identity administrator's session, set `BAO_ADDR` to the trusted HTTPS origin. Confirm the discovery document under `/v1/identity/oidc` has the corresponding issuer and reachable keys. The administrator needs to look up the AppRole alias and reconcile the dedicated signing key, OIDC role, ACL and identity group. The verifier needs read access only to the resulting role's token endpoint and permission to revoke its login session.
4. Use the policy path `state/workloads.json` under the IIS installation directory, or `/etc/laplace/workloads.json` on Linux. The Linux API and verifier can select the same protected file with `LAPLACE_WORKLOAD_POLICY_FILE`. Keep the same environment name and policy through upgrades. Run the command below using the site's actual values, including a reviewed UTC grant expiry.

```sh
python3 secrets/workload-identity.py --policy "$POLICY" --environment "$SITE" \
  --approle "$ROLE" --workspace "$WORKSPACE" --owner "$OWNER" --expires "$EXPIRY" \
  --scope runtime.read --scope explore.read
```

`runtime.read` covers substrate counts, the operation catalog, native storage proof, decomposition and controller status. Add `explore.read` for installed browser inspection. Add `mcp.read` only for workloads that use the hosted MCP read tools. The service rejects explicit quote consumption, administrative changes and writes. Existing entitlement gates still apply.

Reconciliation keeps the principal ID and replaces its scope selection. The enrollment command modifies OpenBao and the specified policy file. Distribute the resulting policy to the corresponding installation using its protected configuration channel if the command runs elsewhere.

## Desktop publication and verification

On an enrolled SSPI desktop, routine IIS publication uses the declared Windows deployer, local databases over verified TLS and the installed owner policy. It checks the served assets, readiness, PostgreSQL text recomposition, provider callbacks and rejection of anonymous access on protected routes. Owner selection changes require explicit enrollment. Keep the installed policy and declaration together.

The publication receipt records the scope as `local-publication`. Run `pwsh -File ./laplace.ps1 verify -Target desktop -Installed` from Operations for the separate service identity check. This requests a workload assertion and checks authenticated API operations, native storage proofs and the remote chess controller. The remote checks remain separate from local deployment success. Provisioning and credential rotation still require the issuer.

On HART-DESKTOP the development launcher and IIS use the same protected grant and the Windows user's DPAPI enrollment. After `laplace.ps1 enroll-development`, run the following from Operations in PowerShell using the installation administrator session and the reviewed expiration. A general client API key in the user's environment does not select the deployment principal.

```powershell
. ./laplace.env.ps1
$site = Get-Content -Raw $env:LAPLACE_IIS_INSTALLATION | ConvertFrom-Json
$dev = Get-Content -Raw development/installation.json | ConvertFrom-Json
$policy = Join-Path $site.directory 'state/workloads.json'
py -3 secrets/workload-identity.py --policy $policy --environment development --approle $dev.bao_role --workspace deployment-verification --owner Laplace-Operations --expires $env:EXPIRY --scope runtime.read
```

## Shared substrate inspection

The optional `substrate.read` scope grants access to the shared, installed read operations in the Laplace extension. These queries can return evidence from across the substrate. Grant it only to principals authorized to see that data. It is separate from `runtime.read` and `explore.read`. Hosted MCP access to `op` and recorded `code_search` also requires `mcp.read`. Filesystem search is local only. The verification role does not require `substrate.read` for routine deployment.

## Verification and withdrawal

The client obtains a fresh signed assertion for each check and closes its OpenBao session. Assertions last up to ten minutes. An explicit `LAPLACE_VERIFICATION_TOKEN` or existing `LAPLACE_API_KEY` selects that credential. Supplying both is an error. The operator token is never exchanged for a billing key. Confirm the workload label and tenant through `/v1/auth/me`, and check the principal ID, environment, scopes and expiry in `/v1/access`.

Run `python3 secrets/workload-identity.py --policy "$POLICY" --revoke "$PRINCIPAL_ID"` against the active policy on every affected API replica. The next request must be denied, including a previously open MCP session. This disables the Laplace grant. For credential compromise, separately revoke the AppRole enrollment through OpenBao. An intentional return to service requires `--reactivate`. Protect restored policies against reintroducing retired grants.

## Test without modifying site access

Build the API tests in Release, then run `python3 tests/workload-identity.py --api`. The test starts a separate loopback OpenBao server with ephemeral state, verifies enrollment and withdrawal, and exercises the assertion in an ASP.NET test host. Set `LAPLACE_TEST_READONLY_DB` to an authorized populated substrate connection and select its matching `LAPLACE_TIER0` for counts, storage proof and decomposition. The test forces read-only SQL. Installed IIS, Linux service, browser and production checks remain separate.

To compare native MCP with the signed HTTP test host on that database, run `python3 acceptance/query_surface.py --profile "$CLIENT_JSON" --test-host` from Operations. The installed client profile selects the runtime and ROMs. Select the matching managed database in `LAPLACE_TEST_READONLY_DB`. Use `--name` for operation families or `--signature` for individual overloads. Set `LAPLACE_TEST_CODE_QUERY` to a recorded identifier present in multiple files to check that hosted MCP pages preserve SQL ordering, snippets and match counts, including an empty path filter result. This test grants shared inspection only in the isolated fixture and reports signatures, availability, row counts and differences without writing row data to the report.
