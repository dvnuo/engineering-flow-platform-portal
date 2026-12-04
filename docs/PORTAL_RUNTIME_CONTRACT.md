# Portal Runtime / Control-Plane Contract

For a member walkthrough, read the [Beginner Guide](BEGINNER_GUIDE.md). For installation and deployment, read the [Operations Guide](OPERATIONS_GUIDE.md). This document describes the integration boundary implemented by Portal.

## 1) Portal role
- Portal is the control plane: UI, proxy, agent/resource registry, and policy/connector-settings (runtime profile) coordination.
- Portal does **not** execute tools/skills itself, and does not own runtime-internal recovery algorithms.
- Runtime is exposed only through the EFP-compatible API surface on service port `:8000`.

## 2) Routing contract
- User-facing proxy route: `/a/{agent_id}/api/*`.
- Portal targets runtime service port `:8000`.
- For chat UX, Portal should prefer `POST /a/{agent_id}/api/chat/stream` (SSE) over waiting for long blocking JSON responses.
- The chat UI uses SSE for response text and a WebSocket at `/a/{agent_id}/api/events` for runtime activity, including tool, permission, question, and connector events. Reverse proxies must support both streaming and WebSocket upgrades.
- Portal checks the member's session and active allowlist entry, agent visibility/ownership, and running state. Administrators can access all agents. Workspace file operations and mutating session endpoints require an owner or administrator even when an agent is shared.
- User-facing proxy requests cannot reach runtime `api/internal/*`, removed SSH endpoints, or the removed direct `api/config` / `api/config/save` settings surface.

## 3) Runtime image
- Portal runs every agent on one runtime: the Python `dvnuo/engineering-flow-platform` runtime image configured by Portal (`DEFAULT_AGENT_IMAGE_REPO` / `DEFAULT_AGENT_IMAGE_TAG`).
- There is no per-agent runtime choice. Agent and assistant-type requests and responses carry no field for one, and unknown request fields are ignored.
- `/api/agents/defaults` returns the runtime image (`image_repo`, `image_tag`), the workspace mount path (`mount_path`), and the repository, branch, and resource defaults.
- Creating an agent without an explicit `image` uses the configured default image.
- The workspace mount path defaults to `/workspace`.
- Portal does not expose multiple Python EFP versions, runtime source overlay, or advanced runtime/source settings controls.

## 4) Assets contract
- Skills directory: `/app/skills`.
- Portal provisions the full selected skill package tree into `/app/skills`; it does not parse skills and does not copy only `SKILL.md`.
- Root-layout skills repositories should expose packages as `<skill-name>/SKILL.md`, with ordinary package files such as `<skill-name>/scripts/...`, `<skill-name>/templates/...`, `<skill-name>/reference/...`, and `<skill-name>/examples/...` preserved.
- Nested layouts are selected with `DEFAULT_SKILL_REPO_SUBDIR`, for example `DEFAULT_SKILL_REPO_SUBDIR=skills` copies `repo/skills/.` directly into `/app/skills`.
- `DEFAULT_SKILL_ASSET_VERSION` is a rollout marker only. Changing it updates Deployment template annotations so pods restart and the skills initContainer reclones same-branch content.
- Workspace default: `/workspace`.
- Behavior assets are provisioned separately from skills. `DEFAULT_AGENT_SETTINGS_REPO_URL`, `DEFAULT_AGENT_SETTINGS_BRANCH`, and `DEFAULT_AGENT_SETTINGS_REPO_SUBDIR` select a package containing required `AGENTS.md` and `instructions/`. The initContainer copies these into the workspace and mirrors instructions into `<workspace>/.efp/instructions/`. Optional `portal/` files provide runtime-served welcome text and starter cards. `DEFAULT_AGENT_SETTINGS_ASSET_VERSION` is the corresponding rollout marker. Agent-specific repository selections can override defaults.
- Portal does not support a runtime source overlay. It runs the configured runtime image and does not clone runtime source into `/app/src` or `/app/.git`.
- Portal does not configure external tools repositories, branches, or mounts. Runtime built-in tools are runtime-owned.

## 5) State contract
- Portal K8s provisioning owns image, workspace, skill asset, and env wiring; runtime owns tools, skills execution, loop control, context shaping, compaction, sessions, permissions, and recovery behavior.
- Portal always sets `EFP_RUNTIME_SESSION_ROOT` under the configured workspace mount (`<workspace>/.efp/runtime`) so runtime sessions, checkpoints, todos, and chat artifacts persist on the agent PVC across pod restarts.
- Each member has exactly one runtime profile row (their connector settings; `runtime_profiles.owner_user_id` is unique), and every agent is bound to its owner's row (`agents.runtime_profile_id`). The Kubernetes Secret stays per row: `efp-profile-{runtime_profile_id}` with `config.json` and `revision`.
- Saving a connector (or `PATCH /api/runtime-profile`) updates that Secret, bumps the row `revision` when the config changed, and restarts the member's running agents that are idle. A busy agent (an active task, or an active chat/task execution updated within the last 2 hours) is not restarted: it keeps its old settings until the member restarts it. Portal records the revision each pod was (re)started with in `agents.profile_revision_applied`; a running agent with an older revision is reported as `settings_restart_pending: true` by `GET /api/agents/status` and `GET /api/agents/{id}/status`, and the UI shows **Restart to apply**. Stopped agents apply the settings on their next start.
- The runtime projects the canonical profile at boot. Readiness uses `/ready` on port 8000 after runtime profile projection succeeds; the pod is probed every 3 seconds for up to 10 minutes, so a start is noticed within seconds.
- An idle assistant is stopped (scaled to zero) after `AGENT_IDLE_STOP_AFTER_SECONDS`, one hour by default, and started again by the next message sent to it. The Portal knows the traffic to an assistant; the runtime knows its work. Before a stop the Portal asks `GET /api/runtime/activity` (`busy`, `chat_runs`, `tasks`, `idle_seconds`): a busy assistant is left running and counts as used now, and one that finished its last work less than the threshold ago counts as used at that moment. A runtime that cannot answer (404 from an image before the endpoint, no response within 5 seconds) is stopped only after the longer `AGENT_IDLE_STOP_UNVERIFIED_AFTER_SECONDS`. An assistant with an active Portal task, or one an enabled delegation rule dispatches to, is not stopped for being idle. See the Operations Guide, Background workers.

## 6) Trace / observability contract
- Portal request middleware creates/binds `X-Trace-Id`.
- Portal forwards runtime trace + identity headers:
  - `X-Trace-Id`
  - `X-Span-Id`
  - `X-Parent-Span-Id`
  - `X-Portal-Task-Id`
  - `X-Portal-Dispatch-Id`
  - `X-Portal-User-Id`
  - `X-Portal-User-Name`
  - `X-Portal-Agent-Name`
- Runtime logs should consume these headers for cross-service correlation.
- Portal sanitizes header values and does not trust browser-spoofed identity/trace headers.
- For user-facing HTTP and WebSocket requests, Portal generates a fresh trace id.
- Browser-supplied `X-Trace-Id` / `X-Request-Id` are not forwarded to runtime as trusted trace ids.
- Runtime receives only Portal-generated trace headers from current log context.

## 7) Migrations / startup
- `alembic upgrade head` is required.
- The supplied Dockerfile's startup command runs migrations before Uvicorn. Direct local Uvicorn startup requires running migrations explicitly first. Application startup verifies schema readiness; it does not create missing tables automatically.
- Do not use `Base.metadata.create_all` as a startup shortcut.

## 8) Smoke / CI
- `integration/scripts/smoke_portal.sh` validates Portal-side contracts only.
- Live runtime contract validation belongs to runtime repo(s) or multi-repo integration.


## 9) Runtime response contract
Portal responsibility:
- Do not execute tools or enforce runtime tool permissions in Portal.
- Render runtime events (reasoning/tool/permission/continuation/progress) as runtime-origin telemetry in Thinking Process.
- Render `completion_state` + related diagnostics explicitly in chat UI for non-success outcomes (`blocked`, `incomplete`, `error`, `empty_final`), instead of presenting them as normal success responses.
- Portal remains control-plane/proxy only; it must not execute tools and must not implement runtime-internal recovery behavior.

Runtime responsibility:
- Never return success with an empty visible assistant response.
- Return non-success completion states such as `blocked`, `incomplete`, `empty_final`, or `error` when no final visible text is available.

## 10) Runtime profile/config contract
- Runtime profiles are Portal-owned only for concise integration context: `llm`, `image_analysis`, `proxy`, `jira`, `confluence`, `github`, `aws`, `jenkins`, `nexus`, `splunk`, `pgsql`, `heet`, `mobile-auto`, `git`, and `debug`.
- Members edit these sections through settings connectors (one connector per service; see [Connectors Contract §7.1](CONNECTORS_CONTRACT.md#71-settings-connectors)), each of which writes only its own sections of the member's single row.
- `debug` is not a member setting: the rendered Secret always carries `debug: {"enabled": true, "log_level": "DEBUG"}`, replacing whatever an older row stored.
- The supported Portal providers are `github_copilot` and `ai_platform`. Portal stores and forwards provider, model, thinking/context defaults, Copilot API key, or AI Platform user credentials. AI Platform host/URI settings are supplied by deployment configuration when the runtime config is materialized. Provider/model normalization and any runtime-specific projection are Portal's responsibility; model execution is the runtime's responsibility.
- LLM provider/model/Copilot API key fields remain part of the supported profile contract alongside AI Platform credentials.
- `image_analysis` is the Image analysis connector: images are read by the `inspect-image` CLI on AI Platform, whatever `llm.provider` is, and nothing of `llm.ai_platform` is copied into it. A member (or the Default connectors) stores `image_analysis.enabled`, `image_analysis.model` (one of the connector's own list, `llm_catalog.IMAGE_ANALYSIS_MODELS`, which holds the models of the AI Platform chat provider: `gpt-5.4`, the GPT-5.6 line, `gpt-6-luna`, `gpt-6-sol` and `gpt-6.1-sol`; coerced on save, default `gpt-5.4`) and `image_analysis.ai_platform.auth.{username,password,usercase}`; switched on, all three account fields are required. The rendered Secret carries the section only when it is on, with the deployment's endpoints added (`ai_platform_config.materialize_image_analysis_config`): `ai_platform.chat.{host,uri}` (always the chat-completions endpoint, never the Responses one), `ai_platform.ib2b.{host,uri}` and `ai_platform.auth.{trust_token_header,tracking_prefix}` next to the account. It is "configured", for the Portal and the runtime alike, when it is on and the account, the chat host and the iB2B host are all present; the Portal then appends `RUNTIME_PROFILE_IMAGE_ANALYSIS_INSTRUCTIONS` to the runtime's `instruction_texts`, and the runtime writes the CLI's own config file from the section (the proxy from `proxy.assignments.image_analysis`).
- Portal stores and forwards proxy and external integration sections that it owns. For the Python EFP runtime this includes enough config for runtime-side file generation:
  - `proxy.enabled`, `proxy.default` (a proxy name), `proxy.proxies[]` with `name` (letters, digits, `-`, `_`), `url` (`http://` or `https://`), `username`, `password`, `no_proxy`, and `proxy.assignments` (connector type -> proxy name or `none`; a connector that is absent follows the default; `aws` and `github` never carry one because their tools only read the environment). A row saved before named proxies, with the flat `url`/`username`/`password`/`no_proxy` keys, reads as one proxy named `default`. The rendered Secret also carries the default entry as those flat keys, so a runtime image from before named proxies keeps its proxy; runtimes that know the list prefer it. In the pod the default proxy is the environment (`HTTPS_PROXY`), and the proxy assigned to a connector is written into that connector's own tool config (`EFP_<PRODUCT>_INSTANCES_<i>_PROXY`, pgsql's per-instance `proxy`, mobile-auto's `browserstack.http_proxy`, the LLM transports).
  - `jira.enabled` and `jira.instances[]` with `name`, `url` (accepted from `url` or `base_url`), `username` (accepted from `username` or `email`), `password`, `token` (accepted from `token` or `api_token`), `project` (accepted from `project` or `project_key`), `api_version`, and per-instance `enabled`.
  - `confluence.enabled` and `confluence.instances[]` with `name`, `url` (accepted from `url` or `base_url`), `username` (accepted from `username` or `email`), `password`, `token` (accepted from `token` or `api_token`), `space` (accepted from `space` or `space_key`), and per-instance `enabled`.
  - `github.enabled`, `github.api_token` (accepted from `api_token`, `token`, or `access_token`), and `github.base_url`.
  - `nexus.enabled`, `nexus.default_instance` and `nexus.instances[]` with `name` (required, unique), `url`, `username`, `password` or `token`, and per-instance `enabled`.
  - `heet.enabled` and `heet.token`, and nothing else: HEET is one service, so the section has no instances and no address. The `heet` CLI carries the address itself; the Portal reads it from `HEET_BASE_URL` for the connector's Test button and for apps. HEET signs in with the token alone, sent bare in the `Authorization` header with `application-name: efp` beside it. A section stored while HEET still had named instances is read as the token of its first usable row. The `heet` CLI sends GET requests only.
  - `splunk.enabled`, `splunk.default_instance` and `splunk.instances[]` with `name`, `url` (the management API, port 8089), `token` or `username`+`password`, `default_index`, `default_earliest`, `max_results` (1..10000), and per-instance `enabled`.
  - `pgsql.enabled`, `pgsql.default_instance`, the settings every instance shares (`pgsql.access`: `read_only` or `read_write`, absent reads as `read_only`; `pgsql.sslmode`: `require`, `verify-ca`, `verify-full`, `prefer`; `pgsql.statement_timeout_seconds` 1..300; `pgsql.max_rows` 1..100000), and `pgsql.instances[]` with `name`, `host`, `port` (1..65535), `database`, `username`, `password`, and per-instance `enabled`. A row saved before the shared settings existed may carry `sslmode`, `statement_timeout_seconds`, `max_rows` or `proxy`; the sanitizer lifts the first three to the section once (the default instance's values, else the first row's) and drops all four from the rows. In the pod the runtime fills each row's `proxy` from `proxy.assignments.pgsql` and the pgsql CLI reads the section settings as `EFP_PGSQL_ACCESS`, `EFP_PGSQL_SSLMODE`, `EFP_PGSQL_STATEMENT_TIMEOUT_SECONDS`, `EFP_PGSQL_MAX_ROWS`. Secrets live only under `password` / `token`.
  - `mobile-auto.enabled`, `mobile-auto.defaults`, and `mobile-auto.browserstack` fields for BrowserStack REST/Appium credentials, proxy, BrowserStackLocal mode, and local binary path.
  - `git.user.name` and `git.user.email`.
- The Python runtime consumes the applied profile config and writes its own external tool files: `ATLASSIAN_CONFIG` / `~/.config/atlassian/config.json` for the `engineering-flow-platform-tools` `jira` and `confluence` CLIs, GitHub CLI host config for `gh`, mobile-auto BrowserStack config in `EFP_CONFIG`, and git user config for `git`.
- Portal does not write those runtime tool files or execute agent business tasks through `jira`, `confluence`, `gh`, `mobile-auto`, `BrowserStackLocal`, or `git`. Portal does perform control-plane operations such as authenticated connection tests and `git ls-remote` branch discovery; Kubernetes initContainers clone the selected behavior/skill assets.
- Portal drops low-level runtime internals for tools, skills, loop control, context shaping, compaction, prompt assembly, structured output, and runtime mode.
- Runtime profile projection and trusted chat metadata carry the sanitized profile context under `config` / `runtime_profile.config`. Profile Secrets store canonical configuration in `config.json`; the runtime applies its boot-time projection to it. If `EFP_CONFIG_KEY` is configured, sensitive values in that Secret are encrypted and the runtime requires the same key. This field encryption does not imply encryption of the Portal database.
- Browser-provided chat `metadata` is untrusted. Portal replaces it with server-owned runtime profile/config/authorization metadata.
- Trusted chat metadata also carries `portal_user` (`{id, username, display_name, github_login?, reply_language, reply_language_strict}`) for the signed-in member, built server-side from the session user. The runtime renders it into the model's system prompt so "my"/"me" resolves to the member rather than to the shared service account behind the Jira, Confluence or GitHub credentials. `github_login` is the member's GitHub login, the username with `GITHUB_USERNAME_SUFFIX` put back, and is sent only when that suffix is configured: with it "my pull requests" names the member instead of `@me`, which is whoever owns the connector's token; browser-supplied `portal_user` / `portal_user_id` / `portal_user_name` values are dropped.
- `portal_user.reply_language` is the language the assistant should answer in (`en`, `zh-Hans`, `zh-Hant-HK`): the Portal's own language, resolved per request from the member's saved Language preference (`PUT /api/auth/me/preferences`, the only language setting), else the browser's `Accept-Language`, else English; `reply_language_strict` is `true` when the member chose the language themselves (always answer in it, until they ask to switch in the chat) and `false` when it follows the browser (a default the member's own messages and requests may override). The runtime turns it into a "Reply language" system-prompt block and omits the block for `en` unless strict; prose follows it, while anything written into repositories or external systems stays English. The Portal fills `portal_user` into chat posts, question/permission answers, message edits (`.../messages/{id}/edit` and `/edit/async`), `.../title/generate` and `.../compact` requests that have a JSON body (a compaction has the session's own model write the summary, so it needs the runtime profile and the session's run settings like a turn does); other session requests, such as `.../history/restore`, are forwarded as they come. On these requests a body's `model` counts as its own model choice like `model_override` (the edit form sends `model`), so saved session run settings do not stand in for it, and `model` is forwarded only as the validated value.

## 11) Runtime tool/catalog contract
- Runtime core tool ids are runtime-owned and should appear in `/api/capabilities` snapshots as `capability_type: "tool"` entries: `apply_patch`, `bash`, `edit`, `glob`, `grep`, `invalid`, `read`, `skill`, `task`, `todowrite`, `webfetch`, `write`.
- Removed legacy aliases such as `read_file`, `write_file`, `list_dir`, `shell_exec`, `shell_status`, `shell_kill`, `todo_write`, `task_status`, `task_cancel`, `skill_list`, and old `fetch` are runtime-owned compatibility decisions, not Portal controls.
- Runtime-owned built-in tools and adapter actions are runtime implementation details, not Portal asset provisioning.
- PR creation / adapter action availability is determined by runtime capability snapshot, built-in runtime tool surface, runtime profile, and permission policy.
- Portal may keep control-plane fallback aliases to avoid mapping gaps, but aliases must not imply a tools repo, tools index, any Portal-managed tools directory/env or external-tools manifest.

## 12) Runtime session API contract

All paths below have the Portal prefix `/a/{agent_id}`. Session contents remain runtime-owned; the Portal metadata registry is not a transcript store.

Core full proxy routes include `GET /a/{agent_id}/api/sessions`, `DELETE /a/{agent_id}/api/sessions/{session_id}`, and `GET /a/{agent_id}/api/sessions/{session_id}/chatlog`.

| Method | Runtime path | Portal use |
|---|---|---|
| GET | `/api/sessions` | List conversations |
| GET | `/api/sessions/{session_id}?view=transcript&limit=N[&before=<message id>]` | Load a page of a conversation and recovery metadata |
| GET | `/api/sessions/{session_id}/chatlog` | Retrieve the runtime chat log |
| DELETE | `/api/sessions/{session_id}` | Delete a conversation |
| POST | `/api/sessions/{session_id}/rename` | Rename with `{ "name": "..." }` |
| GET | `/api/sessions/{session_id}/context-usage` | Approximate context usage and compaction eligibility |
| POST | `/api/sessions/{session_id}/compact` | Summarize the earlier conversation behind a compaction boundary |
| POST | `/api/sessions/{session_id}/history/restore` | Put back the messages an older compaction removed |
| POST | `/api/sessions/{session_id}/messages/{message_id}/edit/async?view=transcript&limit=N` | Edit an earlier user turn and submit it again |
| POST | `/api/sessions/{session_id}/messages/{message_id}/delete-from-here` | Remove that turn and later turns |

The Portal never loads a session whole. It asks for the transcript view: what was said (user and assistant messages, compaction summaries, answered question cards), without tool calls or tool output, in pages of whole turns counted from the end. The answer carries `page` (`has_more`, `before`, `earlier_credits`): the chat draws the last page, puts a "Load earlier messages" row above it while `has_more` is true, and fetches the page in front with `before` when the member clicks the row or scrolls to the top. An earlier page is drawn on its own and inserted above what is on screen, so nothing already shown is redrawn. `earlier_credits` is what the turns above the page cost; the Context panel adds it to the turns on screen for "This session so far". A `404` with `code: "cursor_not_found"` means the `before` message no longer exists, and the chat loads the conversation again. A runtime image from before the view ignores the query and answers with the whole session and no `page`, which the Portal reads as "nothing above". The share page reads the same view, 500 messages a page, until `has_more` is false; a page that fails after the first one is a read to repeat, never a deleted session.

The runtime reports whether manual compaction is supported and eligible. The UI disables it for unsupported, busy, or unauthorized sessions. A compaction removes nothing: the runtime appends a boundary message (`type: "compaction_summary"`, `metadata.compaction_boundary: true`) whose summary the model reads from, and every earlier message stays in the session. The response says `compacted: false` when the conversation was too short to summarize. The chat draws a boundary as a divider with the summary behind it; the share page shows the whole transcript and no divider. Sessions compacted by an older runtime lost their earlier messages to a rewrite; when the session metadata still names `last_manual_compact_checkpoint_id` the divider offers `history/restore`, which rebuilds the transcript from the checkpoints that rewrite left. Portal displays runtime recovery metadata and reconnects to active requests; it does not implement checkpoint recovery itself. Standalone summary, revert, and unrevert controls are not currently provided; the compaction action is the current UI for summarizing older conversation turns.

## 13) On-demand repository checkout contract
- Portal does **not** parse slash commands and does **not** clone user-requested business repositories during pod startup.
- The runtime owns slash command parsing and on-demand checkout flows (for example `/create-pull-request in git repo <url> from branch <head> to <base>`).
- Portal provisions skills assets with initContainers:
  - skills clone target: `/app/skills`
  - root layout: `<skill-name>/SKILL.md`
  - nested layout: `DEFAULT_SKILL_REPO_SUBDIR=skills`
- `GIT_TOKEN` remains initContainer-only for asset clone and is not injected into the main runtime container by default.
- Private business-repo checkout must be authorized by runtime-side provider/runtime-profile credentials (for example GitHub provider token), not by broad Portal/K8s git token injection into runtime.

## 14) Local connector contract

The browser submits top-level local connector hints with an interactive chat request. Portal validates them against the signed-in member's saved local connector settings (`user_connectors`) before injecting trusted runtime metadata. Settings connectors (Jira, GitHub, and the other services) are not sent per request; they reach the runtime through the profile Secret at boot (section 5). A compatible runtime requests the local action over events; the originating Portal browser tab calls its loopback bridge and sends the result back through Portal. The runtime pod does not call the member's loopback address directly. See the [Connectors Contract](CONNECTORS_CONTRACT.md) for envelopes and endpoints.

## 15) Chat attachment contract
- The chatbox uploads each attached file to the runtime before the message is sent, then passes the returned ids in the chat request's `attachments` array. Transcript metadata and retained attachment bytes are described below; finishing a run does not by itself remove the transcript's attachment links.
- Portal routes: `POST /a/{agent_id}/api/files/upload?session_id=...` (dedicated proxy: enforces `EFP_MAX_UPLOAD_MB` and the extension allowlist before forwarding) and `GET /a/{agent_id}/api/files/{file_id}/preview`; `POST .../api/files/parse`, `GET .../api/files/{file_id}` and `DELETE .../api/files/{file_id}` go through the generic proxy.
- Runtime routes: `POST /api/files/upload` (multipart `file` part → `201 {"success": true, "file_id", "filename", "content_type", "size"}`; `413` over the cap, `415` for a disallowed extension or unparseable bytes), `POST /api/files/parse` (`{"file_id"}`), `GET /api/files/{file_id}/preview`, `GET /api/files/{file_id}`, `DELETE /api/files/{file_id}`. A file bound to a session is only visible with that `session_id`.
- The allowlist is Portal-owned: `EFP_CHAT_UPLOAD_EXTENSIONS` (default `pdf,docx,xlsx,csv,txt,log,pptx,zip,md,yaml,yml,json,xml,doc,dot,xls,png,jpg,jpeg,jpe,jfif,tiff,webp,bmp`: what Productivity Suite accepts plus the text formats) renders the composer's file picker, is checked by the upload proxy, and is set together with `EFP_MAX_UPLOAD_MB` on every agent pod so the runtime accepts exactly the same set. `pdf`/`docx`/`xlsx`/`pptx`/`csv` go through their parsers, a `zip` is projected as its listing plus the text files inside, other text formats are projected as UTF-8 text. Images and the office formats the runtime cannot parse (`doc,dot,xls`) are forwarded: stored under the workspace's `uploads/` and listed to the assistant in an "Attached files" handoff (the chat model cannot see them). The assistant reads an image with `inspect-image` when the Image analysis connector is configured (section 10), and otherwise analyzes it through Productivity Suite in the member's browser when the Local bridge is on, which is also the only route for `doc,dot,xls`. No chat provider is sent image parts unless the deployment sets `EFP_CHAT_VISION` (Portal setting of the same name, default off; when on, Portal writes `EFP_CHAT_VISION=1` into every agent pod next to `EFP_MAX_UPLOAD_MB`, and the runtime also reads the older `EFP_COPILOT_VISION_VIA_CHAT` as the same switch). A listed binary format that is neither parsed nor forwarded is rejected at upload (`415`).
- A runtime that answers `404` on `/api/files/upload` predates this contract; the Portal reports that as `502` with an explicit "restart on a current runtime image" message.
- Transcript contract: the model receives the composed prompt (projected file context ahead of the question), but the persisted user turn carries `metadata.original_user_message`, `metadata.display_attachments` (`file_id`, `name`, `content_type`, `size`, `type`, `parsed`) and `metadata.internal_model_content_hidden`; `GET /api/sessions/{id}` surfaces them as `display_content` and `attachments`, and the Portal renders the member's words plus one chip per file. Attachment bytes stay on the runtime until the session is deleted (or `EFP_CHAT_UPLOAD_RETENTION_DAYS`, default 30, expires them), so a chip links to `GET /a/{agent_id}/api/files/{file_id}?session_id=...` (inline; `download=1` for a download) and the proxy passes the runtime's `Content-Disposition` through. The proxy hardens that response on its own as well: html, svg and xml are always sent as a download and every attachment response carries `X-Content-Type-Options: nosniff`, so an uploaded page never runs under the Portal's origin.

## 16) Starter card and picker contract
- Starter cards come from the behavior-pack branch an assistant booted with (`portal/cards.yaml`), served by the runtime at `GET /api/personalization`. The page asks with `?v=2`; a runtime that predates version 2 ignores the parameter and answers with the cards it knows.
- A card is `{title, description, icon, prompt, input?}`; `input` is `{label, placeholder}` plus three optional keys: `source` (a picker source id), `params` (a small flat mapping handed to that source) and `multiline`. Version 2 adds `fields` (1 to 6 of `{name, label, type, placeholder, required, source?, params?, options?, multiple?, default?, accept?}`, `type` one of `text`, `textarea`, `choice`, `file`) and `template` (the prompt, with one `{{name}}` per field). The runtime validates all of it and drops what does not fit, so the page never receives a template naming a field it was not given. A card may carry both forms; a page without the form dialog falls back to `prompt` + `input`.
- Picker sources are the Portal's: `GET /api/suggestions` lists them (`{sources: [{id, connector, searchable, uses_agent}]}`), `GET /api/suggestions/{source}?q=&agent_id=&p.<name>=&recent=` answers `{source, state, groups: [{id, items: [{value, title, subtitle?, meta?, badge?, status?, count?, url?, fields?}]}], connector?, reason?, identity?}` with `Cache-Control: no-store`. `state` is `ok`, `not_configured` (the connector is off or has no credentials) or `unavailable` (`reason`: `timeout`, `unauthorized`, `rate_limited`, `unreachable`, `tls`, `error`). A card naming a source this Portal lacks, and any state but `ok`, leaves the member the text box the card always had.
- Sources: `jira.issues` (`p.types`, `p.lead=assigned`), `jira.projects`, `github.pull_requests`, `github.branches`, `github.repos`, `github.paths` (`p.repo`), `confluence.pages`, `ci.failed_builds` (reads `recent`, the values the member used with the card before), `mobile.stories`, `portal.mobile_runs`, `aws.accounts`. They are read with the signed-in member's effective connector settings, along the egress the connector's Test button uses (proxy plan, `PORTAL_CA_BUNDLE`); no credential, host or user id is taken from the request. Answers are kept per member for a minute and never stored.
- "Me" is always the signed-in Portal member, never the account behind the connector's credential: that account is very often a shared service account, whether an administrator put it into the Default connectors or a member typed it into their own settings, so the connector's mode says nothing about whose account it is. The member is named by their Portal username (GitHub: with `GITHUB_USERNAME_SUFFIX` put back; on a GitHub Enterprise Server the bare username is the second guess). `identity` in the answer is `personal` when the credential's own account is that same person (`@me`, `currentUser()` and viewing history are then theirs), `shared` when it is another account and the member exists in that system (queries name them, viewing history is not offered, and Jira's recent projects are read from the member's issues), or `unknown` when the member cannot be found there (Jira and Confluence Cloud, which have no usernames, always end here): only search is offered, and the account's own work is never listed in the member's place.
- Only an item's `value` goes into the prompt: an issue key, a link, a branch with its repository and that repository's default branch. `title` and `subtitle` come from systems other people write into and are display only.
- An item's `fields` answer other fields of the card's form by name: picking a `github.branches` row fills a field called `base` with the repository's default branch (and `repo`, `branch` where the card has them). A field the member typed in, or one the card gave a default, is left alone; one an earlier pick filled follows the new pick.
- `github.branches` lists the member's recent branches from GitHub's own record of what they did: the repositories of their recent pull requests, of their event feed and their own are found first, then the activity log (`GET /repos/{owner}/{repo}/activity?actor=`) of the six most recent is read. The event feed alone is hours behind and is only a supplement. One further GraphQL request confirms the list (the branch still exists, whether anyone opened a pull request for it) while there is time for it; on a slow link the list is shown as found. A GitHub Enterprise Server without the activity endpoint falls back to the feed.
- Two sources read the selected assistant's runtime, only for its owner or an administrator: `GET /api/workspace/repos` (`{repos: [{path, name, remote_url, host, repo, branch, head, upstream, default_branch, ahead, dirty, last_commit_at}], truncated}`; a runtime without it answers `404` and the group is omitted) for branches checked out in the workspace, and the existing `GET /api/server-files` for `mobile/scenarios/<KEY>/scenarios.json`.
- A question raised by the runtime's `question` tool may carry `metadata.source` and `metadata.source_params`; the question card then lists that source under its answer box. The answer is still a plain string on the existing `question/respond` path.
- Every question on the card can be answered. `custom: false` removes the answer box only while the question has a labelled option to pick; one with none (no options, labels all blank, or a source named in their place) keeps the box, whatever the request says. "Send answer" needs an answer for each question and, when one is missing, names it, marks it and scrolls it into view inside the card. The card posts one answer per question; a line typed in the composer instead is posted as a single answer for the whole card.
- `GET /api/sessions/{session_id}/pending-input` is authoritative only when it answers: a read that fails leaves the card as it is, and a later read that succeeds puts it away or replaces it.
- The composer offers `jira.issues`, `github.pull_requests` and `confluence.pages` after a `#`; a pick replaces the `#...` with the item's `value`.
- A card whose input names `github.pull_requests` or `ci.failed_builds` shows a count when its `review_requested` or `pr_checks` group has rows ("2 to review", "1 failed"). It is the request the picker makes on the click, made when the cards are painted; no other source is asked before a card is opened.

## 17) Portal identity contract
- Portal derives one trust token per agent: `HMAC-SHA256(key=SECRET_KEY, message="agent-trust:v1:" + agent_id)`, hex encoded. Nothing is stored.
- The agent pod receives it as the environment variable `EFP_PORTAL_TRUST_TOKEN`.
- Portal sends it as the header `X-Portal-Trust-Token` on every request it makes to that agent's runtime: the user-facing proxy (JSON, SSE, downloads, uploads), the `/api/events` WebSocket handshake, task dispatch / status / cancel, `GET /ready`, `GET /api/runtime/activity`, `GET /api/models`, `GET /api/capabilities` and the share pages. Browser-supplied values of this header are never forwarded.
- A runtime that has the variable must require the matching header before it trusts `X-Portal-Author-Source: portal` and the identity headers; a runtime without the variable behaves as before.
- The runtime sends the same header on its calls to Portal `/api/internal/agents/{agent_id}/...`. Portal rejects a token that does not belong to the agent in the path with 401; a call without the header is rejected only when `INTERNAL_API_AUTH_REQUIRED=true`.
- `/api/internal/*` is for callers inside the cluster: Portal answers 404 when such a request arrives through a reverse proxy (`X-Forwarded-For` or `X-Real-IP` present), unless `INTERNAL_API_BLOCK_FORWARDED=false`.
- Changing `SECRET_KEY` changes every token; agents must be restarted to receive the new one.
