# Laplace infrastructure

Start with the host and domain map in §12 of the core. Read the section for the boundary in question. Paths below are relative to `Laplace-Operations` unless prefixed with `Laplace/` or `Laplace-Engine/`.

## Desktop MCP and database search

1. Check the client with `codex mcp get laplace`. Expect Streamable HTTP at `https://dev.hartonomous.com/mcp` and `bearer_token_env_var = "LAPLACE_DESKTOP_MCP_KEY"`. Codex reads its process environment. After a user environment change, check tool discovery from a process that inherited it. Keep credential values out of output, arguments and source control.
2. IIS site and pool `laplace-mono` host the managed API. `Laplace/app/Laplace.Endpoints.OpenAICompat/EndpointMappings.Mcp.cs` maps `/mcp` and `/v1/mcp`. A Laplace API key can authenticate as a bearer. Workload identity and installation credentials are distinct options. Google and Microsoft callbacks handle browser login. A 401 on initialize and a tool denying `platform.read` after login require different investigations.
3. Check `mcp_runtime` for machine, binary and PID, then `health` for the substrate fingerprint and index counts. Match the fingerprint to `laplace_fingerprint()` on the declared database. Check the active IIS package in `E:\Data\Laplace\services\laplace-mono-api\web\active.json` and its `releases/<revision>/iis-package.json`. The local CLI has its own `E:\Data\Laplace\clients\laplace\installation.json`.
4. For hosted code search, check `source_status` for the witness `Laplace Workspace`. Its recipe is `Laplace-Engine/recipes/workspace-code/source`. Registration, testimony and searchable files are separate checks. Operators can check `ops.source_status('Laplace Workspace')` and count rows in `laplace_witnesses_named()` where `name='Laplace Workspace'`. For full verification, `acceptance/workspace_integrity.py` expects one published trunk and compares its files and structure with an independent checkout.
5. Check `code_search` with `source: substrate` against a declaration at the indexed revision. For example, check `McpEndpoints` in `EndpointMappings.Mcp.cs` and a second repository's `lp_text_decompose`. Verify returned paths and contents, then test an absent identifier. A healthy database or a hit in unrelated data files proves no workspace coverage. `Laplace/app/Laplace.Mcp/SubstrateTools.Search.cs` separates the database search from `source: workspace`. The MCP `reindex` tool refreshes only the in-memory workspace index. Database ingestion is opt-in and `workspace-code` supersedes the previous reading.

Client registrations live in `~/.codex/config.toml`, `~/.claude.json`, `~/.copilot/mcp-config.json`, `~/.gemini/config/mcp_config.json` and `%APPDATA%\Code\User\mcp.json`. Inspect endpoint names and authentication methods without printing headers.

Some clients also register `laplace-code` at `/modular/mcp`. This is a separate IIS child application in pool `laplace-modular-web`. Its deployment target is retired in `installation/Deploy-Desktop.ps1`. For an existing installation, compare `state/hosting.json` and the release referenced by `state/native.json` under `E:\Data\Laplace\services\laplace-modular-web`. An application problem response can identify a missing native reader even when IIS started the worker. Check WAS events and the response body before attributing a 503 to a stopped pool.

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

- Operations pins component revisions in `components.lock.tsv`. Product delivery builds on hart-server and transfers a verified archive to hart-prod. Cloud qualification is selected separately by `qualify_cloud`. See the workflows in §12. Compare the running service and database with the release actually installed.
- `cloud/installation.json` declares the GCP project, instance and zone. `cloud/operator.ps1`, `cloud/lease.sh` and `cloud/idle-stop.py` govern VM lifecycle. `secrets/application-runtime-installation.json` declares application placement. Never copy credential material into this guide.
- `acceptance/cloud-off-serving.ps1 -InspectFallback` checks whether production uses hart-server without changing VM power. `acceptance/serving_route.py` compares configuration, API readiness, active client sockets, PostgreSQL sessions and the database fingerprint. Full cloud-off acceptance also requires a stopped VM and checks the public API and MCP.
- `backup/jobs.psd1` declares backup sets, exclusions and landing locations. The Laplace set covers repositories and work. Its ingest entry is manifest-only. Check `backup/recovery.ps1` and `backup/restore-application.py` for recovery scope before assuming a restore covers source payloads or PostgreSQL.
