# Laplace infrastructure

Start with the host and domain map in §12 of the core. Read the section for the boundary in question. Paths below are relative to `Laplace-Operations` unless prefixed with `Laplace/` or `Laplace-Engine/`.

## Desktop MCP and database search

1. Check the client with `codex mcp get laplace`. Expect Streamable HTTP at `https://dev.hartonomous.com/mcp` and `bearer_token_env_var = "LAPLACE_DESKTOP_MCP_KEY"`. Codex reads its process environment. After a user environment change, check tool discovery from a process that inherited it. Keep credential values out of output, arguments and source control.
2. IIS site and pool `laplace-mono` host the managed API. `Laplace/app/Laplace.Endpoints.OpenAICompat/EndpointMappings.Mcp.cs` maps `/mcp` and `/v1/mcp`. A Laplace API key can authenticate as a bearer. Workload identity and installation credentials are distinct options. Google and Microsoft callbacks handle browser login. A 401 on initialize and a tool denying `platform.read` after login require different investigations.
3. Check `mcp_runtime` for machine, binary and PID, then `health` for registry readiness, mask presence, registration count and reader pool state. See `Laplace/app/Laplace.Mcp/SubstrateTools.Graph.cs`. Obtain the substrate fingerprint separately via `laplace_fingerprint()` on the declared database and verify the serving connection independently. Check the active IIS package in `E:\Data\Laplace\services\laplace-mono-api\web\active.json` and its `releases/<revision>/iis-package.json`. The local CLI has its own `E:\Data\Laplace\clients\laplace\installation.json`.
4. For hosted code search, check `source_status` for `workspace-code` and its witness `Laplace Workspace`. If the tool requires `platform.read`, use an authorized read-only connection to check registration with `laplace_witnesses_named()`. The recipe `Laplace-Engine/recipes/workspace-code/source` declares intended inputs. Check the installed recipe separately. A registered witness can predate a changed recipe.
5. Check `code_search` with `source: substrate` against a declaration at the indexed revision. For example, check `McpEndpoints` in `EndpointMappings.Mcp.cs` and a second repository's `lp_text_decompose`. Verify returned paths and contents, then test an absent identifier. A healthy database or a hit in unrelated data files proves no workspace coverage. `Laplace/app/Laplace.Mcp/SubstrateTools.Search.cs` separates the database search from `source: workspace`. The MCP `reindex` tool refreshes only the in-memory workspace index. Database ingestion is opt-in and `workspace-code` supersedes the previous reading.
6. For a path check, set `LAPLACE_CONNINFO` to the authorized database connection using integrated authentication or libpq credential storage. From the workspace root run `python Laplace-Operations/acceptance/workspace_paths.py Laplace-UI/apps/laplace/src/CoreApp.tsx Laplace/app/Laplace.Endpoints.OpenAICompat/EndpointMappings.Mcp.cs` with the paths relevant to the task. Inspect the trunk ID and per-file comparison. `acceptance/workspace_integrity.py` checks the full trunk and its structure. Neither check refreshes it.

Client registrations live in `~/.codex/config.toml`, `~/.claude.json`, `~/.copilot/mcp-config.json`, `~/.gemini/config/mcp_config.json` and `%APPDATA%\Code\User\mcp.json`. Inspect endpoint names and authentication methods without printing headers.

Some clients also register `laplace-code` at `/modular/mcp`. This is a separate IIS child application in pool `laplace-modular-web`. Its deployment target is retired in `installation/Deploy-Desktop.ps1`. For an existing installation, compare `state/hosting.json` and the release referenced by `state/native.json` under `E:\Data\Laplace\services\laplace-modular-web`. An application problem response can identify a missing native reader even when IIS started the worker. Check WAS events and the response body before attributing a 503 to a stopped pool.

## Desktop UI identification

- Inspect `Laplace/scripts/windows-components.py` and `Laplace/scripts/web-artifact.py` in the working tree and at the release revision. If the builder supports `dist-dir`, run `python Laplace/scripts/web-artifact.py dist-dir --root Laplace` in the build environment. Check `LAPLACE_UI_ROOT`, `LAPLACE_USE_LEGACY_WEB` and the selected package. Other revisions can build `Laplace/web` directly.
- For `Laplace-UI`, `scripts/build-deploy.mjs` defines the app mounts and writes `dist/laplace-ui.manifest.json`. Compare this with `wwwroot` in the active IIS package identified above. Use the builder’s `digest --directory` on both trees. A match establishes equality of the artifacts checked. Verify source inputs separately, including local edits, and check the assets actually served on the changed routes.

## DNS, transport and identity

| Boundary | Declaration and verification |
| --- | --- |
| Browser names | `network/environments.json` declares origins and providers. `network/configure-dns.ps1` checks Cloudflare CNAMEs for dev and staging with proxying off. Only `-Apply` changes records. These aliases alone establish neither public reachability nor the production ingress configuration. |
| Private network | `network/tailscale-policy.hujson` defines IPv4, IPv6 and directional grants. The LAN router is `192.168.1.1`, server `.2`, desktop `.3`. Check local firewalls separately. `network/openwrt-private-dns.ps1` derives LAN DNS records from named peers. `network/tailscale-dns.sh --check` verifies the Linux MagicDNS resolver. |
| Desktop | `installation/Deploy-Desktop.ps1` publishes the IIS package separately from the modular client. `Laplace/deploy/windows/Install-IisRuntime.ps1` and `iis-runtime.ps1` cover activation and health. Windows SSPI authenticates the desktop database connection. |
| Staging TLS | `Laplace/deploy/private-origins.json` and `Laplace/deploy/linux/configure-nginx.py` bind HTTPS to the server LAN and Tailscale addresses on 443, apply a client allowlist and use the certificate under `/etc/ssl/hartonomous.com`. |
| Linux upstreams | `Laplace/deploy/linux/{site-host.sh,nginx-laplace.conf}` define the internal listener (default 8080), API (loopback 5187) and exact `/mcp` route (loopback 5190). Check installed overrides, especially `LAPLACE_MCP_UPSTREAM`, before identifying the serving host. |
| Browser identity | `network/verify-routes.ps1` uses `service-paths.py` with `environments.json` by default to check UI, health and callback construction. Check provider registration independently. The production browser origin uses `www` while `Laplace/deploy/identity-environments.json` lists an API-host Google callback. Preserve that distinction when tracing a redirect. |

## Delivery, continuity and recovery

Use one deployment target. `deploy desktop` resolves the Windows client, IIS package, PostgreSQL and verification from the local component graph. `deploy staging` builds locally on hart-server. Add `-QualifyCloud` (Linux `--qualify-cloud`) to staging for a separate hardware check. `deploy production` includes the leased cloud build and both activation gates. Use `-Plan` to preview or `-Wait` to follow the owning workflow. The Linux options are `--plan` and `--wait`.

Treat hart-server and HART-DESKTOP as metered. Never relay datasets, toolchains or production archives through them. Keep downloads on the runner consuming the input. The production delivery queue owns selection through readback, including automatic delivery from main.

| Runner | Production responsibility | Evidence required before proceeding |
| --- | --- | --- |
| hart-prod | Inventory installed files and check publisher permissions | Path-bound hashes and working UCI activation |
| hart-server | Resolve Native, PostgreSQL, Engine, MCP, UCI and Salty-Suite. Check linked readers, deploy or recheck the modular runtime, reconcile the populated substrate and inventory staging | Published lock, database and cache readback, six-file digest and local inventory |
| hart-cloud | Fetch pinned inputs directly, build the product, verify the local extension and migrations, compare AVX-512 with scalar results | Same application and lock as staging, matching cache digest, one sealed archive and its SHA-256 |
| hart-server then hart-prod | Each runner pulls the same archive, verifies reused files, applies its application schema, activates the packaged services and connector and reads back the installed revision | Production waits for staging readback. Verify the receiver receipts, connector invocation, active connection and public response |

Hart-cloud resolves native dependencies from the fresh installation tree. Shared prefixes can retain older modules for existing database sessions. Only files selected by the build's `.native-runtime.sha256` enter the native package, with the pinned Zstandard runtime applied before the application receipt is sealed.

The shared archive omits files already present on staging. Its manifest binds their paths, sizes, modes and hashes. Hart-prod pulls a separate compressed stream for any of those files it lacks and checks each against that same manifest. This lets staging reuse its installed bytes after an interrupted promotion. Runner logs, repository changes and inventory metadata still use the network. The cloud lease is released after packaging. Qualification leaves production database routing unchanged.

The UCI publisher prepares `/opt/laplace-uci/releases/sha256-<payload-digest>/<source-revision>` before application activation. The same commit can have different binaries on different builders. Verify the entire connector payload against the application package, the `current` symlink, a fresh systemd invocation and the live listener.

Host provisioning and repair belong to `setup.sh` and the product's `deploy/linux/site-host.sh`. The site stage reconciles release permissions for an installed UCI service and checks the unprivileged publisher. A new connector host also needs its installation declaration, service identity and local secrets from Laplace-UCI. Routine delivery uses the deployment group and systemd path units. Keep the modular service's system filesystem read-only. Its private streams are created in the declared writable work directory.

| Selection | Owner | Inspect |
| --- | --- | --- |
| Component revisions | Operations `.github/workflows/laplace.yml` | `components.lock.tsv` advances after installed modular activation, compatibility checks and reads. The product can request a components-only run. Inspect the linked run if qualification fails. |
| PostgreSQL | Operations `deploy.sh`, product `deploy/linux/site.sh` | Compare `pg_extension`, the active control file, C bindings and the SHA-256 prefix of the selected module. The system installation uses `$libdir`. A product module can be selected through the database library path. Verify with a new session. |
| Prepared inputs | Native and Engine | Tier 0, flags and layout, highway, chess, pull routes. PostgreSQL selects five caches. The flags layout travels with flags. Check database settings and digests against the installed release. |
| Product | Laplace `.github/workflows/laplace.yml` and `promote-product.yml` | App and web revisions, component lock, runtime digest receipt, Native and Engine copies at the app root, CLI, managed MCP, migrations, UCI and Lichess. The connector is published independently from the same payload. Check its current link and service invocation. |
| Active installations | `laplace-ops inventory --installed --json` | Compares GitHub main, lock, staging, production and live database state. A nonzero result identifies drift or missing evidence. The continuity probe requires a matching production socket and session on hart-server. Use the selected database's own verification after a deliberate traffic switch. |

Component-only work is a maintenance operation. Desktop installs the modular client, staging verifies and records modular revisions without promoting the product, and cloud requests explicit product qualification. A normal deployment never requests a database drop or reseed.

- On hart-server, Operations publishes a versioned modular package through `/hosting/laplace/modular/current`. Check `readlink -f /hosting/laplace/modular/current` and `/hosting/laplace/modular/current/bin/laplace --where`. Compare the resolved release, recipes, firmware, database and ROM fingerprint with `/opt/laplace/bin/laplace --where` when investigating differing results. Both installations can point to the same substrate while running different readers or decomposers.
- Verify each surface separately. The Operations lock identifies staged components. For the product inspect the deployed app revision and its delivery run. For a hosted request inspect the selected upstream and runtime. For PostgreSQL check the bound module in `pg_proc.probin`. A change in one of these can leave the other three unchanged.

- Operations pins component revisions in `components.lock.tsv`. Automatic component notifications request product delivery before changing staging. Check the linked component job and both receiver jobs in the product run. A successful dispatch alone proves only that the request was accepted.
- `cloud/installation.json` declares the GCP project, instance and zone. `cloud/operator.ps1`, `cloud/lease.sh` and `cloud/idle-stop.py` govern VM lifecycle. `secrets/application-runtime-installation.json` declares application placement. Never copy credential material into this guide.
- `acceptance/cloud-off-serving.ps1 -InspectFallback` checks whether production uses hart-server without changing VM power. `acceptance/serving_route.py` compares configuration, API readiness, active client sockets, PostgreSQL sessions and the database fingerprint. Full cloud-off acceptance also requires a stopped VM and checks the public API and MCP.
- `backup/jobs.psd1` declares backup sets, exclusions and landing locations. The Laplace set covers repositories and work. Its ingest entry is manifest-only. Check `backup/recovery.ps1` and `backup/restore-application.py` for recovery scope before assuming a restore covers source payloads or PostgreSQL.
