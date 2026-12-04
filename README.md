# Engineering Flow Platform Portal

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115.0-green.svg)](https://fastapi.tiangolo.com/)

Portal is the web interface and control plane for Engineering Flow Platform. Members create assistants, chat, set up connectors, and delegate work. The EFP runtime executes the work.

## Documentation

| Start here | What it covers |
|---|---|
| [Beginner Guide](docs/BEGINNER_GUIDE.md) | Complete English walkthrough with screenshots: sign-in, assistants, chat, files, connectors, tasks, delegations, administration, and troubleshooting. |
| [Operations Guide](docs/OPERATIONS_GUIDE.md) | Installation, configuration, upgrades, backups, runtime provisioning, and operational checks. |
| [Kubernetes deployment](k8s/README.md) | The manifests supplied with this repository. |
| [Portal / Runtime Contract](docs/PORTAL_RUNTIME_CONTRACT.md) | Runtime boundaries, configuration, routing, sessions, and assets. |
| [Connectors Contract](docs/CONNECTORS_CONTRACT.md) | Portal, runtime, and local bridge protocol. |
| [Desktop Contract](docs/DESKTOP_CONTRACT.md) | Sign-in, connector settings and tool downloads for the desktop app. |
| [Phase 5 Productization](docs/PHASE5_PRODUCTIZATION.md) | Capability snapshots, session metadata, and task supersession. |
| [Integration smoke checks](integration/README.md) | Portal contract checks and their limits. |

See the [full documentation index](docs/README.md) for troubleshooting, screenshot provenance, and the documentation review record. The application also includes **Help**, setup guidance in connector panels, and a first-run tour.

---

## Features

- **Agent Management** - Create, start, stop, delete, share agents
- **Web Chat UI** - Chat with EFP agents via reverse proxy
- **Connectors** - One connector per service, set up once and used by all of a member's assistants: the model provider (GitHub Copilot or AI Platform), image analysis, Jira, Confluence, GitHub (with Git commit identity), Jenkins, Nexus, HEET, AWS, Splunk, PostgreSQL, BrowserStack, proxy, and the local browser
- **File Management** - Upload files, preview attachments
- **Session History** - View past conversations
- **Usage Tracking** - Monitor agent usage and costs
- **Skills** - Discover available workflows by typing `/` in chat or choosing a task/delegation skill
- **Tasks and Delegations** - Run tasks and configure work triggered by schedules or supported external sources
- **Local Bridge Connector** - The EFP local bridge (`efp-bridge`) on the member's computer: lets a compatible runtime use a managed Chrome window there and, where the member switches it on in the bridge's own settings, files in folders they authorise and command lines in their shell; it also holds BrowserStack devices for the Mobile testing panel
- **Administration** - Manage member access, groups (each with its own default connectors and group administrators), assistant types, and default connectors
- **Diagrams** - A `` ```mermaid `` fence in an assistant reply renders inline with a Diagram | Code switch; Copy hands back the source for a README, a pull request, or Confluence Gliffy's Mermaid import

---

## Quick Start

### Prerequisites

- Python 3.11+
- Git, to obtain the source
- SQLite support included in the standard Python distribution

This starts the Portal UI and database. `K8S_ENABLED=false` does not start a local assistant runtime. Working chat, runtime files, and tools require a separately reachable runtime; production assistant provisioning uses Kubernetes. See the [Operations Guide](docs/OPERATIONS_GUIDE.md).

### Setup

```bash
# Run in the repository root. On Windows, see the PowerShell commands below.
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

# Use your own values and keep them out of source control.
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
read -r -s -p "Initial administrator password: " BOOTSTRAP_ADMIN_PASSWORD
export BOOTSTRAP_ADMIN_PASSWORD

# Apply schema migrations (required for both first-time setup and upgrades)
alembic upgrade head

# Start server
uvicorn app.main:app --reload
```

On Windows PowerShell, use:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:SECRET_KEY = (& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))")
$bootstrapCredential = Get-Credential -UserName admin -Message "Choose the initial Portal administrator password"
$env:BOOTSTRAP_ADMIN_PASSWORD = $bootstrapCredential.GetNetworkCredential().Password
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Environment variables above last only for the current shell. For subsequent starts, persist a stable `SECRET_KEY` and the required settings in a private `.env` file or your deployment's secret store. Protect the `.env` file and never commit it.

For local Python development, migrations are still a manual prerequisite (`alembic upgrade head`) before starting `uvicorn`.

Open `http://localhost:8000/admlogin` to sign in as the bootstrap administrator. Members use `/login`, which offers enabled external sign-in methods. The password form appears there only when both SSO and Copilot login are disabled.

**Admin account** (first startup - requires env vars):
- Username: Set `BOOTSTRAP_ADMIN_USERNAME=admin` (defaults to `admin`)
- Password: Set `BOOTSTRAP_ADMIN_PASSWORD` to a strong initial password

The configured bootstrap administrator is created when missing and automatically added to the allowlist. Seed additional usernames with `PORTAL_USER_ALLOWLIST=alice,bob`, or manage access, roles, and usage in **Administration → User Management**. Members are created on their first SSO or GitHub Copilot sign-in; self-service password registration has been removed. Every authenticated request requires an active allowlist entry, so removing a member's access blocks subsequent requests from existing sessions. The roles are `user` and `admin`; administrators can manage every assistant. Migration `20260825_0033` converts the retired `viewer` role to `user`.

## Configuration

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `DATABASE_URL` | SQLite database path | `sqlite:///./portal.db` |
| `SECRET_KEY` | Signs member sessions and derives each assistant's trust token. Required: outside `DEBUG` the Portal refuses to start while it is unset, empty or the built-in default. Changing it signs every member out and requires restarting the assistants | `change-me-in-production` (refused) |
| `ALLOW_INSECURE_SECRET_KEY` | `true` lets an installation that never set `SECRET_KEY` keep starting with the built-in default, with a warning at every start. Sessions and assistant trust tokens are forgeable in that state | `false` |
| `EFP_CONFIG_KEY` | Optional field-encryption key for credentials in the per-member connector-settings Kubernetes Secrets; runtime agents need the matching key. This does not encrypt the Portal database | (empty) |
| `BOOTSTRAP_ADMIN_USERNAME` | Admin username | `admin` |
| `BOOTSTRAP_ADMIN_PASSWORD` | Admin password | (empty - must be set) |
| `PORTAL_USER_ALLOWLIST` | Comma, semicolon, or newline-separated usernames seeded into the access allowlist on startup (`REGISTRATION_ALLOWLIST` is accepted as a legacy alias) | (empty) |
| `PORTAL_SUPPORT_CONTACT` | Shown on the "not on the allowlist" page so a blocked user knows who can grant access (a name, team channel, or `mailto:`/`https:` link) | (empty) |
| `AVATAR_PHOTO_HOST` | Host of the company photo directory, e.g. `https://photos.company.com` (scheme optional). The account button at the bottom of the rail shows `<host>/casual/square/<first four characters of the username>/<username>.jpg`, fetched by the member's browser, so use an `https` host when the portal itself is served over https or the browser blocks the picture as mixed content; empty, or a member without a picture, shows initials instead | (empty) |
| `BASE_URI` | Public origin of the portal (no trailing slash); required with SSO so the callback `BASE_URI/auth` matches the redirect URI registered at the IdP. When it starts with `https://` and `SESSION_COOKIE_NAME` is left at its default, the session cookie becomes `__Host-portal_session` with `Secure` (the old cookie is not read, so members sign in once more); otherwise the cookie keeps its name and flags and the Portal warns at startup | (empty) |
| `ORIGIN_GUARD_ENABLED` | Answer 403 to a POST / PUT / PATCH / DELETE that carries the session cookie but was not made by one of the Portal's own pages (`Sec-Fetch-Site`, else `Origin` compared with the request's `Host` and `BASE_URI`), and refuse an events WebSocket handshake from another origin by the same rule (behind a proxy that replaces `Host`, set `BASE_URI`: not every browser sends `Sec-Fetch-Site` on a WebSocket handshake). Requests without the cookie, non-browser clients and the token-authenticated `/api/internal/`, `/api/app-sdk/`, `/api/app-host/` prefixes are not affected | `true` |
| `SSO_ISSUER_URL` | OpenID Connect issuer / Keycloak realm base URL, e.g. `https://sso.example.com/realms/persons`. Empty disables SSO; `/login` shows the password form only if Copilot login is also disabled. `/admlogin` always offers the password form | (empty) |
| `SSO_INTERNAL_ISSUER_URL` | Issuer base the portal calls server-side for the token exchange, when it reaches the IdP through a different host than the browser (e.g. `http://keycloak.sso.svc.cluster.local:8080/realms/persons`); empty uses `SSO_ISSUER_URL` | (empty) |
| `SSO_CLIENT_ID` | OIDC client id | `webapp` |
| `SSO_CLIENT_SECRET` | OIDC client secret, only for confidential clients | (empty) |
| `SSO_SCOPE` | Scope requested on the authorize redirect | `read write` |
| `SSO_VERIFY_TLS` | Verify the IdP's TLS certificate during the token exchange. Install your internal CA in the trust store when needed; disabling verification is suitable only for isolated diagnosis | `true` |
| `USAGE_ROLLUP_WORKER_ENABLED` | Keep the daily usage rollups (`usage_daily_rollups`, read by Administration > Usage) current: every `USAGE_ROLLUP_WORKER_INTERVAL_SECONDS` (3600) the worker recomputes the last `USAGE_ROLLUP_WINDOW_DAYS` (3) days from `agent_executions`, after an initial `USAGE_ROLLUP_WORKER_INITIAL_DELAY_SECONDS` (60) | `true` |
| `EXECUTION_RETENTION_DAYS` | Terminal rows of `agent_executions` older than this are deleted by the same worker after their days are rolled up, so the Usage sums survive; `0` keeps every execution | `365` |
| `MEMBER_CREDIT_NOTICE_THRESHOLD` | A monthly AI-credits guideline per member. Above it the member's Usage panel and the Context panel say so; it is a notice, not a limit. `0` shows the month's figure without a guideline | `0` |
| `ERROR_LOG_ENABLED` | Collect failures for **Administration > Errors** into `error_events`: runs that ended failed or stale, assistants whose runtime failed, connector tests that failed, Portal responses of 500 or more (and unhandled exceptions) and warnings or errors from the Portal's own loggers; messages are redacted first. | `true` |
| `ERROR_LOG_RETENTION_DAYS` | Error events last seen more than this many days ago are deleted (0 keeps them); `ERROR_LOG_MAX_ROWS` (`50000`) caps the table, oldest first. Pruned hourly by the error log writer. | `90` |
| `ERROR_LOG_CAPTURE_LEVEL` | The lowest Portal log level that becomes an error event: `WARNING` or `ERROR`. | `WARNING` |
| `APPS_ENABLED` | Turn on Apps: members register a directory of a GitHub repository as a web app, the Portal reads it with the platform's service account and hands it to the app host (a separate service in the cluster) that installs and runs it. While it is off every Apps route answers 404 (`/api/apps`, `/api/app-host/v1`, `/api/app-sdk/v1`, `/apps/launch/{slug}`) and nothing runs in the background | `false` |
| `APPS_PUBLIC_BASE_URL` | The app host as browsers reach it, a sibling hostname of the Portal's, e.g. `https://app.example.com` (no trailing slash). An app is opened at `<this>/<slug>/` and the launch page sends signed-in visitors back to `<this>/_efp/callback` | (empty) |
| `APPS_HOST_INTERNAL_URL` | The app host's manager API as the Portal reaches it inside the cluster, e.g. `http://efp-apps.efp-apps.svc:9000`. Never called through an outbound proxy | (empty) |
| `APPS_HOST_API_TOKEN` | The one shared secret between the Portal and the app host, sent as a bearer token in both directions (the host's `EFP_HOST_API_TOKEN`). Empty rejects every call from the host. Keep `/api/app-host/` off the public ingress | (empty) |
| `APPS_ANYONE_ENABLED` | Allow apps that need no sign-in. Each one still needs a system administrator's approval; until then (and while this is off) such an app is open to every member. Such an app always uses its owner's connectors: a visitor without an account has none of their own | `false` |
| `APPS_DEFAULT_DAILY_CREDITS` | What one app may spend a day of its owner's model provider, in AI credits, unless a system administrator gave the app its own figure; `APPS_DEFAULT_DAILY_TOKENS` (`2000000`) is the same for tokens. A model call is refused (`budget_exceeded`) once either figure is reached, until the next UTC midnight; `0` refuses every call. An image call (`POST /api/app-sdk/v1/images/inspect`, answered on the owner's Image analysis connector) is counted as a model call against the same figures. On an app whose owner chose **Each person's own** connectors (the calls then run on the model provider and connectors of the member who is using the app, who is asked once on the app's launch page), the same two figures hold for each member apart, and what a member spends there is counted in their own usage | `50` |
| `APPS_SDK_RATE_PER_MINUTE` | Calls of the SDK API (`/api/app-sdk/v1`, authenticated by the app's token alone) one app may make a minute; `0` sets no limit. One of its calls is large by design: an image call carries up to four images of 5 MiB, about 28 MB of JSON (the Portal refuses a body over 40 MiB unread), so an ingress in front of `/api/app-sdk/` must allow that size (`proxy-body-size`; the shipped `30m` does) | `120` |
| `APPS_GIT_AUTH_PAT` | The service account's token for reading app repositories through the GitHub REST API (the Portal image has no `git`); empty uses `GIT_REPO_AUTH_PAT`. When the account cannot read a repository the member is told which account to add as a read-only collaborator | (empty) |
| `APPS_GITHUB_API_URL` | The GitHub REST API apps are read from; `https://<host>/api/v3` for GitHub Enterprise Server. Repositories must live on that GitHub. Calls follow the platform's Proxy connector when one is set up, else `GITHUB_PROXY_URL` | `https://api.github.com` |
| `APPS_MAX_BUNDLE_MB` | The largest code tarball of a commit the Portal downloads and hands to the app host | `200` |
| `APPS_DELETED_RETENTION_DAYS` | How long the data of a deleted app stays on the app host before the Portal has it removed (deleting an app keeps its data unless the owner asks otherwise); `0` keeps it for good | `30` |
| `PORTAL_CA_BUNDLE` | Extra CA certificates the connector **Test** probes trust: a PEM file or a directory of PEM files, mounted into the Portal pod. The probes verify against the container's system store, certifi and this bundle, so a Jira, Jenkins or proxy behind an internal CA that the runtime images already trust is also trusted by Test; without it the probe reports `TLS certificate verification failed` while the assistant works | (empty) |
| `GITHUB_USERNAME_SUFFIX` | Enterprise suffix on GitHub logins (`_emucompany` in `12345678_emucompany`); it is stripped so the portal username is the employee id, matching the allowlist and SSO. Empty keeps the GitHub login | (empty) |
| `GITHUB_PROXY_URL` | How the portal reaches github.com for the Copilot device flow and user lookup: empty honours `HTTP(S)_PROXY`/`NO_PROXY` from the pod environment, `direct` ignores them, or an explicit proxy URL such as `http://proxy.corp:3128` | (empty) |
| `GITHUB_HTTP_TIMEOUT_SECONDS` | Timeout for those github.com calls | `30` |
| `SSO_PROXY_URL` | Same semantics for the server-side SSO token exchange; set `direct` when `HTTPS_PROXY` is present in the pod but the IdP must be reached without it | (empty) |
| `COPILOT_LOGIN_ENABLED` | Offer "Sign in with GitHub Copilot" on the login page (GitHub device flow; a first sign-in creates the member and stores the Copilot token in their Model provider connector) | `true` |
| `GITHUB_ENTERPRISE_SSO_URL` | Enterprise SSO page members must sign in to (new tab) before the Copilot authorization starts, e.g. `https://github.com/enterprises/<slug>/sso`; shown as step 1 on the login page and in every "Authorize GitHub Copilot" card (Model provider connector, Default connectors); empty skips that step | (empty) |
| `PORTAL_INTERNAL_BASE_URL` | Required when Runtime must call back into Portal internal APIs (`adapter:portal:*` / internal callbacks); not a universal startup requirement | (empty) |
| `INTERNAL_API_BLOCK_FORWARDED` | `/api/internal/` and `/api/app-host/` answer 404 to a request that came through a reverse proxy (it carries `X-Forwarded-For` or `X-Real-IP`); runtimes call `PORTAL_INTERNAL_BASE_URL` directly. Disable only when runtimes can reach the Portal solely through a proxy that adds one of those headers | `true` |
| `INTERNAL_API_AUTH_REQUIRED` | `/api/internal/agents/{agent_id}/...` always rejects a wrong `X-Portal-Trust-Token` (the assistant's `EFP_PORTAL_TRUST_TOKEN`). `true` also rejects a call without one; turn it on once every assistant has been restarted onto a runtime image that sends it | `false` |
| `RUNTIME_CAPABILITY_CATALOG_SNAPSHOT_JSON` | Optional runtime capability snapshot JSON for Portal validation/alignment; invalid/empty falls back to deterministic local seed mappings | (empty) |
| `AI_PLATFORM_CHAT_HOST` | Centrally managed AI Platform chat service host | (empty) |
| `AI_PLATFORM_CHAT_URI` | Centrally managed AI Platform chat-completions path | `/v1/api/v1/chat/completions` |
| `AI_PLATFORM_RESPONSES_URI` | Optional AI Platform Responses API path on the chat host, e.g. `/v1/{usercase}/responses`; `{usercase}` is filled from the member's Model provider credential. Empty keeps the runtime on chat/completions | (empty) |
| `AI_PLATFORM_IB2B_HOST` | Centrally managed iB2B token service host | (empty) |
| `AI_PLATFORM_IB2B_URI` | Centrally managed iB2B token exchange path | (empty) |
| `AI_PLATFORM_TRUST_TOKEN_HEADER` | Header used to send the exchanged trust token | `X-XXXX-E2E-Trust-Token` |
| `AI_PLATFORM_TRACKING_PREFIX` | Prefix for AI Platform correlation/session IDs | `EFP` |
| `HEET_BASE_URL` | Address of the HEET API (the part before paths such as `/people/v2`), read by the HEET connector's Test button and by apps that call HEET; members enter a token only | (empty) |
| `K8S_ENABLED` | Enable Kubernetes integration | `false` |
| `K8S_INCLUSTER` | Use in-cluster config | `true` |
| `K8S_KUBECONFIG` | Path to kubeconfig | `/etc/rancher/k3s/k3s.yaml` |
| `K8S_AGENT_SERVICE_TYPE` | Agent service type (ClusterIP/NodePort) | `ClusterIP` |
| `K8S_GIT_TOKEN_KEY` | Secret key name for git token in `efp-agents-secret` | `GIT_TOKEN` |
| `GIT_REPO_AUTH_USERNAME` | Username for Portal git branch lookups via `GIT_ASKPASS` | `x-access-token` |
| `GIT_REPO_AUTH_PAT` | PAT/token for Portal git branch lookups; `GIT_PAT` and `GIT_TOKEN` are accepted aliases | (empty) |
| `GIT_REPO_LS_REMOTE_TIMEOUT_SECONDS` | Timeout for Portal git branch lookup requests | `12` |
| `K8S_NODE_IP` | Node IP for NodePort proxy (auto-detected if not set) | (auto-detect) |
| `AGENTS_NAMESPACE` | Agents namespace | `efp-agents` |
| `K8S_STORAGE_CLASS` | Storage class for PVC | `local-path` |
| `K8S_PVC_ACCESS_MODES` | PVC access modes | `["ReadWriteOnce"]` |
| `DEFAULT_AGENT_IMAGE_REPO` | Default agent image repository (the runtime image) | `ghcr.io/dvnuo/engineering-flow-platform` |
| `DEFAULT_AGENT_IMAGE_TAG` | Default agent image tag | `latest` |
| `DEFAULT_AGENT_CPU` | CPU request for a new agent pod (empty leaves the request unset) | `100m` |
| `DEFAULT_AGENT_MEMORY` | Memory request for a new agent pod (empty leaves the request unset) | `512Mi` |
| `DEFAULT_AGENT_CPU_LIMIT` | CPU limit for agent pods (empty disables the limit) | `2` |
| `DEFAULT_AGENT_MEMORY_LIMIT` | Memory limit for agent pods (empty disables the limit) | `2Gi` |
| `DEFAULT_AGENT_EPHEMERAL_STORAGE` | Local-disk request for agent pods: the container's writable layer, `/tmp` and logs, not the workspace volume (empty leaves it unset) | empty |
| `DEFAULT_AGENT_EPHEMERAL_STORAGE_LIMIT` | Local-disk limit for agent pods; a pod that writes more is evicted with that reason (empty leaves it unset) | empty |
| `EFP_SHELL_MEMORY_GUARD_PERCENT` | Passed to every agent pod when set: the share of the memory limit at which the runtime stops the command that is filling the assistant (`0` switches that off; empty keeps the runtime's default of 90) | empty |
| `EFP_SHELL_CAPTURE_MAX_BYTES` | Passed to every agent pod when set: how many bytes of each of a command's output streams the runtime holds (empty keeps the runtime's default of 8 MiB) | empty |
| `EFP_MAX_UPLOAD_MB` | Per-file size cap for chatbox attachments and workspace uploads; passed to every agent pod so the runtime enforces the same cap (the ingress `proxy-body-size` must allow it too) | `25` |
| `EFP_CHAT_VISION` | Whether the chat model is sent images. Off, no chat provider gets image parts: attached images are read through the Image analysis connector (`inspect-image` on AI Platform), else Productivity Suite. On, Portal passes `EFP_CHAT_VISION=1` to every agent pod and the runtime inlines images into the chat request, whatever the provider | `false` |
| `EFP_CHAT_UPLOAD_EXTENSIONS` | Comma-separated file extensions the chatbox may attach (case-insensitive, dots optional); drives the composer's file picker, is enforced by the upload proxy, and is passed to every agent pod. Images and `doc`, `dot`, `xls` are stored and listed to the assistant, which reads an image through the Image analysis connector or Productivity Suite; the chat model itself is sent images only with `EFP_CHAT_VISION` on. `pdf`, `docx`, `xlsx`, `pptx`, `csv` go through their parsers, a `zip` is projected as its listing plus the text files inside, and any text format (`txt`, `md`, `log`, `json`, `yaml`, `xml`, source files, ...; UTF-8 or GB18030/GBK) is projected as text; a listed binary format the runtime cannot parse is still rejected at upload. Running assistants pick up a change after a restart | `pdf,docx,xlsx,csv,txt,log,pptx,zip,md,yaml,yml,json,xml,doc,dot,xls,png,jpg,jpeg,jpe,jfif,tiff,webp,bmp` |
| `DEFAULT_AGENT_SETTINGS_REPO_URL` | Default behavior repository, containing `AGENTS.md` and `instructions/` | `https://github.com/dvnuo/engineering-flow-platform-agents` |
| `DEFAULT_AGENT_SETTINGS_BRANCH` | Behavior repository branch | `master` |
| `DEFAULT_AGENT_SETTINGS_REPO_SUBDIR` | Directory containing the behavior package; empty uses the repository root | (empty) |
| `DEFAULT_AGENT_SETTINGS_ASSET_VERSION` | Behavior package rollout marker; changing it forces a reclone on rollout | (empty) |
| `DEFAULT_SKILL_REPO_URL` | Default skills repository | `https://github.com/dvnuo/engineering-flow-platform-skills` |
| `DEFAULT_SKILL_BRANCH` | Skills repository branch | `master` |
| `DEFAULT_SKILL_REPO_SUBDIR` | Optional subdirectory within the skills repo to provision into `/app/skills`, for example `skills` or `packages/skills` | (empty) |
| `DEFAULT_SKILL_ASSET_VERSION` | Optional rollout marker for skill assets; change it to recreate pods and reclone when tracking the same git branch | (empty) |
| `CONNECTORS_ENABLED` | Offer the local connectors (the local bridge on the member's computer; see `docs/CONNECTORS_CONTRACT.md`). `false` hides them from the Connectors menu and `/api/connectors`; the menu and the service connectors stay available | `true` |
| `LOCAL_BRIDGE_DOWNLOAD_URL` | Download link template for the EFP local bridge packages (`efp-bridge-{platform}.zip`) shown in Connectors → Local bridge; `{platform}` expands to `windows-amd64`, `windows-arm64`, `darwin-arm64`, `darwin-amd64`, `linux-amd64`, or `linux-arm64` (a URL without it hands one package to every system); empty serves `app/static/downloads/efp-bridge-{platform}.zip`, the zips built by `scripts/local-bridge/package.sh` in the tools repository | (empty) |
| `LOCAL_BRIDGE_VERSION` | Version label shown next to that download | (empty) |
| `LOCAL_BRIDGE_BROWSER_START_URL` | First tab of the EFP browser window whenever the bridge opens or reopens it: an absolute http(s) URL, or a path such as `/app` resolved against this Portal's origin; empty opens the Portal origin | (empty) |
| `IDLE_AGENT_STOP_WORKER_ENABLED` | Automatically stop assistants that have had no traffic and no work in flight; a message sent to a stopped assistant starts it again | `true` |
| `AGENT_IDLE_STOP_AFTER_SECONDS` | Idle time before an assistant is stopped (`0` switches idle stops off) | `3600` (1 hour) |
| `AGENT_IDLE_STOP_UNVERIFIED_AFTER_SECONDS` | Idle time before an assistant is stopped when its runtime cannot say whether it is busy (an older runtime image, a pod that does not answer) | `259200` (3 days) |

This table highlights commonly used settings. [app/config.py](app/config.py) is the complete source of defaults; the [Operations Guide](docs/OPERATIONS_GUIDE.md) explains deployment-specific settings, worker intervals, and credentials.

For K8s init clone (GitHub/GitHub Enterprise HTTPS), Portal uses token-only auth: `GIT_TOKEN` is injected via secret key mapping, and `GIT_ASKPASS` responds to username prompts with fixed `x-access-token` (no username setting and no credential-in-URL rewrite). The Kubernetes manifests also expose `efp-portal-secret.GIT_TOKEN` to the Portal main container as `GIT_REPO_AUTH_PAT` so `/api/git-repos/branches` can list private repository branches during agent creation.

Kubernetes runtime provisioning behavior:
- Portal provisions the EFP runtime for every agent; there is one runtime and nothing to choose per agent.
- The runtime image comes from `DEFAULT_AGENT_IMAGE_REPO` / `DEFAULT_AGENT_IMAGE_TAG`.
- `/api/agents/defaults` exposes the runtime image (`image_repo`, `image_tag`), the workspace mount path, and the repository, branch, and resource defaults for agent creation/editing.
- New agents mount `/workspace` by default.
- Portal has no alternate Python EFP runtime versions, no runtime source overlay, and no runtime/source settings surface.
- Portal mounts `/app/skills` when a skill repo/default exists.
- Portal does not parse slash commands and does not clone user-requested business repos at pod startup.
- Runtime owns on-demand checkout flows such as `/create-pull-request in git repo <url> from branch <head> to <base>`.
- Skills repo is cloned by Portal initContainers into `/app/skills`.
- Portal does not parse skills and does not copy only `SKILL.md`; it provisions the full selected skill package tree.
- Root-layout skill repos should contain entries such as `<skill-name>/SKILL.md`, `<skill-name>/scripts/...`, `<skill-name>/templates/...`, `<skill-name>/reference/...`, or `<skill-name>/examples/...`.
- Nested skill repo layouts can be enabled with `DEFAULT_SKILL_REPO_SUBDIR=skills`, which copies `repo/skills/.` directly into `/app/skills` instead of nesting it as `/app/skills/skills`.
- `DEFAULT_SKILL_ASSET_VERSION` is not used for git checkout. Change it to update the Deployment template annotation and force a pod rollout/reclone when the same branch content changes.
- Portal does not configure external tools repo/branch/mounts; runtime built-in tools are runtime-owned.
- `GIT_TOKEN` is used by git-clone initContainers. Portal's main container receives the Portal secret token as `GIT_REPO_AUTH_PAT` for branch listing only; agent runtime main containers still do not receive the broad clone token.
- Private business-repo checkout authorization should come from connector/provider credentials (for example GitHub provider token), not from broad K8s clone token injection to main runtime.
- Connector settings (stored as each member's runtime profile row) are the Portal-owned control-plane source for Jira, Confluence, GitHub, and git user config. Portal stores and forwards those sections; the Python runtime writes `ATLASSIAN_CONFIG` / Atlassian CLI config, `gh` hosts config, and git user config inside the runtime container.
- Behavior repositories provision `AGENTS.md`, `instructions/`, and optional `portal/` personalization assets into the workspace. See the [assets contract](docs/PORTAL_RUNTIME_CONTRACT.md#4-assets-contract).
- Portal remains the control plane; runtime owns tools, skills execution, loop control, context shaping, compaction, sessions, permissions, and runtime tool availability (built-in tools + connector settings + permission policy).

Local default is `K8S_ENABLED=false`. Kubernetes manifests set `K8S_ENABLED=true` explicitly. For production Kubernetes, configure storage class/access mode via env or manifests.

### Phase 5 control-plane contract

- Portal remains the only user-facing entry point and forwards Portal identity headers to Runtime.
- Portal runtime requests use the current trusted Portal source/header contract in the in-VPC topology.
- EFP `adapter:portal:*` callbacks require `PORTAL_INTERNAL_BASE_URL`.

### Session Metadata Registry (internal)

- Registry key semantics: **`(agent_id, session_id)`** (agent-scoped), not globally-unique `session_id`.
- Exact upsert/get:
  - `PUT /api/internal/agents/{agent_id}/sessions/{session_id}/metadata`
  - `GET /api/internal/agents/{agent_id}/sessions/{session_id}/metadata`
- List/query:
  - `GET /api/internal/agents/{agent_id}/sessions/metadata`
  - optional filters: `latest_event_state`, `current_task_id`

### GitHub review supersession lifecycle

- For GitHub `pull_request_review_requested`, Portal dedupes exact duplicates by `(owner/repo/pull_number/reviewer/head_sha)`.
- When a newer `head_sha` arrives, Portal creates a new review task and marks older active review tasks as `stale`.
- `stale` is treated as a superseded terminal state; late runtime results do not overwrite a task already marked `stale`.

### Schema upgrade

Portal requires Alembic migrations before startup for both first-time setup on a new database and upgrades of an existing database:

```bash
alembic upgrade head
```

---

## Architecture

### Components

```
┌─────────────┐     ┌─────────────────┐     ┌──────────────┐
│   Portal    │────▶│  Proxy Service  │────▶│ EFP Runtime  │
│  (FastAPI)  │     │  (/a/{id}/*)    │     │  (Port 8000) │
└─────────────┘     └─────────────────┘     └──────────────┘
       │                                              │
       ▼                                              ▼
┌─────────────┐                               ┌──────────────┐
│   SQLite    │                               │   Jira/      │
│  (Metadata) │                               │  Confluence  │
└─────────────┘                               └──────────────┘
```

### Project Structure

```
app/
├── main.py           # Application entry point
├── config.py         # Configuration loading
├── deps.py           # FastAPI dependencies
├── web.py            # Web routes & API
├── api/              # API endpoints
│   └── auth.py       # Authentication
├── help/             # Help centre topics, one markdown file each (see help/README.md)
├── models/           # SQLAlchemy models
├── repositories/     # Data access layer
├── schemas/          # Pydantic schemas
├── services/         # Business logic
│   ├── auth_service.py
│   ├── k8s_service.py
│   └── proxy_service.py
├── static/           # CSS, JS
│   ├── css/
│   └── js/
│       └── chat_ui.js  # Chat UI
└── templates/        # HTML templates
    ├── app.html
    ├── login.html
    └── partials/
```

---

## Agent Proxy

Portal proxies requests to EFP runtime at `/a/{agent_id}/*`:

- `/a/{agent_id}/api/chat/stream` - Streaming chat (SSE), used by the chat UI
- `/a/{agent_id}/api/chat` - Non-streaming chat API
- `/a/{agent_id}/api/files/*` - File operations
- `/a/{agent_id}/api/events` - WebSocket events

The proxy validates:
- User has active allowlist access; the agent belongs to them, is public, or they are an administrator
- Agent is in `running` state
- Workspace file operations and session mutations require the owner or an administrator

---

## Connectors

Each member has one set of connector settings, and every assistant they own uses it. Open **Connectors** on the rail; the list is grouped by category and each connector has its own panel with setup guidance, a **Test** button where one applies, and **Save**. In Kubernetes deployments, saving updates the member's Secret and restarts their running assistants that are idle. A busy assistant (an active task or chat) keeps running with its old settings and shows **Restart to apply** until the member restarts it; stopped assistants pick the settings up at their next start.

### Model provider
- Provider selection: **GitHub Copilot** or **AI Platform**
- Model, default thinking level, and default context size
- Copilot authorization/API key, or AI Platform username, password, and usercase

Choose from the model catalog offered for the selected provider; standalone OpenAI and Anthropic providers are not offered. AI Platform service endpoints are deployment-managed.

### Image analysis
- An AI Platform account (username, password, usercase) and the model that reads images through the `inspect-image` CLI, whichever provider the member chats with
- Usually one shared account set in Default connectors, which every member's connector follows until they customize it
- An app's owner can turn it on for an app (the app's **Settings**): the app then asks questions about images through the SDK API, the Portal answers them with this connector's account and model, and each call counts against the app's daily limit

The chat model itself is not sent images unless the deployment sets `EFP_CHAT_VISION`. Without this connector, attached images go to Productivity Suite in the member's browser.

### Service connectors
- **Jira**, **Confluence**, and **Jenkins** - Multiple named instances and their applicable credentials
- **Nexus**, **Splunk**, and **PostgreSQL** - Read-only troubleshooting instances (artifact lookups, log searches, schema and query inspection), addressed by name with `--instance`
- **HEET** - Read-only engineering metrics (applications, changes and releases, pipelines, people, code contributions, code assistant usage), reached with a personal HEET token
- **GitHub** - Personal access token, plus the Git commit name and email
- **AWS** - Configured organizational credentials
- **BrowserStack** - REST/Appium credentials and local-testing options
- **Proxy** - Outbound HTTP proxy for the assistants

Runtime debug logging is always on (`DEBUG`) and is not a member setting.

Follow **How to set this up** in each connector panel or the [Beginner Guide](docs/BEGINNER_GUIDE.md). Runtime images must include the corresponding tools.

### File Upload

Files are proxied to EFP runtime:

```
POST /a/{agent_id}/api/files/upload
Content-Type: multipart/form-data
file: <binary>
```

---

## Deployment

### Kubernetes

Use [k8s/README.md](k8s/README.md) and the [Operations Guide](docs/OPERATIONS_GUIDE.md) to configure storage, secrets, service accounts, and ingress before applying the deployment. The main manifest is [k8s/efp-portal-deployment.yaml](k8s/efp-portal-deployment.yaml); the alternative is [k8s/portal-git-clone/efp-portal-deployment.yaml](k8s/portal-git-clone/efp-portal-deployment.yaml). They define the same deployment, so choose one.

These manifests use a git-clone overlay. Mount application code and migration assets from the same cloned revision (`/app/app`, `/app/alembic`, and `/app/alembic.ini`) so Alembic revisions match application code. An image tag alone does not pin application code if the initContainer still follows a moving branch.

### Docker

Container startup runs `alembic upgrade head` automatically before launching Uvicorn. Create a private `.env` containing `SECRET_KEY` and `BOOTSTRAP_ADMIN_PASSWORD` before this example; add any further deployment settings there.

```bash
docker run -d \
  --name portal \
  -p 8000:8000 \
  --env-file .env \
  -e K8S_ENABLED=false \
  -e DATABASE_URL=sqlite:////data/portal.db \
  -e FORWARDED_ALLOW_IPS=127.0.0.1 \
  -v portal-data:/data \
  ghcr.io/dvnuo/engineering-flow-platform-portal:latest
```

The named volume retains the database when the container is replaced. Open `/admlogin` for the initial administrator. For production, choose a tested image version and configure trusted proxy addresses to match your ingress. This example runs Portal only; it does not provision assistant containers.

---

## Development

### Local Development

See Quick Start section for setup. Run with debug logging:

```bash
uvicorn app.main:app --reload --log-level debug
```

Access `http://localhost:8000/app`

### Adding New Features

1. Add model in `app/models/`
2. Add schema in `app/schemas/`
3. Add repository in `app/repositories/`
4. Add service in `app/services/`
5. Add routes in `app/web.py` or `app/api/`

---

## API Endpoints

### Authentication

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/login` | GET | Enabled external sign-in methods; password fallback when both are disabled |
| `/admlogin` | GET | Administrator/password sign-in page |
| `/login/sso` | GET | Start configured company SSO flow |
| `/auth` | GET | SSO callback |
| `/api/auth/copilot/start` | POST | Start Copilot device sign-in |
| `/api/auth/copilot/check` | POST | Check device authorization and establish the session |
| `/api/auth/login` | POST | Password login for an existing account |
| `/api/auth/logout` | POST | Logout |
| `/api/auth/me` | GET | Get current user |

`/register` redirects to `/login`. There is no `/api/auth/register` route.

### Agents

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/agents/mine` | GET | List user's agents |
| `/api/agents/public` | GET | List public agents |
| `/api/agents` | POST | Create agent |
| `/api/agents/{id}` | GET | Get agent details |
| `/api/agents/{id}` | DELETE | Delete agent |
| `/api/agents/{id}/start` | POST | Start agent |
| `/api/agents/{id}/stop` | POST | Stop agent |
| `/api/agents/{id}/restart` | POST | Restart agent |
| `/api/agents/{id}/share` | POST | Share agent |
| `/api/agents/{id}/unshare` | POST | Unshare agent |
| `/api/agents/{id}/status` | GET | Get agent status |
| `/api/agents/{id}/delete-runtime` | POST | Delete the agent and its runtime. Workspace files on the shared volume are kept. |

### Agent Proxy

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/a/{agent_id}/api/chat` | POST | Chat with agent |
| `/a/{agent_id}/api/chat/stream` | POST | Stream chat response using SSE |
| `/a/{agent_id}/api/events` | WebSocket | Runtime progress, permission, question, and connector events |
| `/a/{agent_id}/api/files/upload` | POST | Upload file |
| `/a/{agent_id}/api/files/{id}` | GET | Retrieve an attachment |

This is an entrypoint list, not the full API reference. The running Portal exposes OpenAPI at `/docs` and `/openapi.json`; runtime-owned endpoints are described by the runtime and the [Portal / Runtime Contract](docs/PORTAL_RUNTIME_CONTRACT.md).

---

## Tech Stack

- **Backend**: FastAPI, SQLAlchemy, SQLite
- **Frontend**: HTMX, Alpine.js, Tailwind CSS, markdown-it, highlight.js, Mermaid (all vendored under `app/static/lib/`; `mermaid.min.js` 11.15.0 is fetched on demand when a reply carries a diagram)
- **Deployment**: Kubernetes (EKS), Docker

---

## License

MIT License
