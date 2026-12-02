# Connectors Contract (Portal ↔ Runtime ↔ Local bridge)

Status: v2 (protocol_version 2). Companion to the [Portal / Runtime Contract](PORTAL_RUNTIME_CONTRACT.md). Connectors
are the one place a member configures what their assistants can reach. There are two kinds (registry:
`app/services/connector_registry.py`): **settings** connectors for services the assistant signs in to from its pod
(the model provider, Jira, GitHub, AWS, ...; see §7.1), and **local** connectors for a program on the member's own PC.
The one local connector type is `local_bridge`. Sections 1–6 and 9–11 describe the local transport. Every
transport-level name there is connector-type agnostic, so further local types only add a registry entry and a
page module.

Version 2 is not compatible with version 1: the page, the runtime and the bridge are deployed together, and a member
with a version 1 bridge is asked to install the current one (§10).

For installation and use, see the [Beginner Guide](BEGINNER_GUIDE.md). Portal code implements the page, proxy, and settings portions below. Runtime tool behavior and the loopback HTTP service are companion requirements implemented in the runtime/tools repositories; a Portal-only smoke test cannot validate them end to end.

## 0. Terms

| Term | Meaning |
|---|---|
| connector | A per-user capability an assistant can use. A **local** connector's settings are stored in Portal table `user_connectors`, keyed by `(owner_user_id, connector_type)`, and never enter a pod. A **settings** connector's values are sections of the member's single settings row (`runtime_profiles`, §7.1). |
| connector_type | Stable string id, e.g. `local_bridge`, `jira`, `llm`. |
| kind | `local` (needs the chat page as a bridge to the user's machine) or `settings` (the runtime talks to the service directly with credentials delivered through the pod Secret at boot). |
| client_id | Random id generated per Portal browser tab (`sessionStorage`). Identifies which tab (and therefore which machine) executes local requests for one chat turn. |
| bridge | The page-side client plus the local program it talks to: `efp-bridge` from `engineering-flow-platform-tools`. Its HTTP API, its permissions and its settings page are specified in that repository's `docs/BRIDGE.md`; this document says what the Portal and the runtime do with it. |
| capability | One of the four things the bridge can do on the member's computer: `browser` (a Chrome window that belongs to EFP), `mobile` (recording, used by the Mobile testing panel, never by an assistant), `files` (the folders the member authorised), `terminal` (command lines in the member's shell). The member switches each one on or off on the bridge's own settings page, on their computer; neither the Portal nor an assistant can. |
| pairing key | A random string the page keeps per browser profile (`localStorage`) and hands the bridge in the start link. The bridge answers nothing but `/ping` without it. |
| session | The browser session on the member's computer a `browser.*` command runs in: `default`, the shared EFP window, or `agent-<assistant id>` when the member gave that assistant an own window (the panel behind the arrow next to the composer's Local bridge pill; kept per assistant in `localStorage`). |
| job | What every bridge command is. One that outlasts a request (a long command line, a build upload, a command waiting for the member's confirmation) is followed by its id. |

## 1. Chat request (page → Portal)

The page adds a **top-level** `connectors` object to `POST /a/{agent_id}/api/chat` and
`POST /a/{agent_id}/api/chat/stream`. It is never placed inside `metadata` (the proxy replaces client metadata).

```json
{
  "message": "...", "session_id": "...", "request_id": "...",
  "connectors": {
    "local_bridge": {
      "client_id": "tab-7f3a9c", "protocol_version": 2,
      "capabilities": ["browser", "files", "terminal"],
      "computer": { "os": "windows", "shell": "powershell", "home": "C:\\Users\\me",
                    "folders": [ { "path": "C:\\Users\\me\\Documents\\efp", "access": "write" } ] }
    }
  }
}
```

Rules
- Only local connector types the user has **enabled** in Connectors are sent. Settings connectors never travel in this object; they reach the runtime through the pod Secret (§7.1).
- The Local bridge page also requires a Chromium browser, the chat's **Local bridge** pill switched on, and a bridge that is reachable, paired, and speaks protocol 2. Keep the originating Portal tab open while a request is running.
- `capabilities` are the bridge capabilities switched on on the member's computer, as the page last read them from `/ping`, without `mobile`. An empty list sends no connector.
- `computer` is what the assistant needs to address that computer: `os` (`windows`, `darwin`, `linux`), the default `shell` and `home` when the terminal is on, and the authorised `folders` when files are on. It comes from `/ping` as well.
- `client_id`: 1–64 chars, `[A-Za-z0-9_-]`.
- Absent or invalid `connectors` means "no connectors for this turn".
- The same top-level object rides on `POST /a/{agent_id}/api/sessions/{session_id}/question/respond` and
  `.../permission/respond` (sent by `interactive_input.js`): an answer to a card resumes the parked turn on a
  request of its own, and the resumed run can reach the member's computer only if the answering tab is named again.

## 2. Runtime metadata injected by Portal (Portal → runtime)

`app/api/proxy.py` validates the object against `user_connectors` and injects the
server-trusted form into the runtime execution metadata:

```json
"metadata": {
  "connectors": {
    "local_bridge": {
      "enabled": true,
      "client_id": "tab-7f3a9c",
      "protocol_version": 2,
      "capabilities": ["browser", "files", "terminal"],
      "computer": { "os": "windows", "shell": "powershell", "home": "C:\\Users\\me",
                    "folders": [ { "path": "C:\\Users\\me\\Documents\\efp", "access": "write" } ] },
      "config": { "auto_enable_in_new_chats": true, "preferred_port": 8765 }
    }
  }
}
```

- A type that is not enabled for the user is **omitted** (not `enabled:false`).
- `capabilities` keeps only `browser`, `files` and `terminal`, each once; a hint without any of them, or with a
  `protocol_version` below 2, is omitted like a disabled type. `computer` is kept as data, bounded: `os` one of the
  three names, `shell` at most 32 characters of `[a-z0-9_-]`, `home` and each folder `path` at most 400 characters,
  at most 32 folders, `access` `read` or `write`; anything else is dropped. The values are the page's and the runtime
  treats them as such: they decide which tools an assistant is offered and what its prompt says about the computer,
  never what the bridge allows.
- There is no `enable_browser_tool`: the runtime offers the tool of each capability listed (§3), for interactive chat only.
- The proxy gives the two respond posts of §1 the same treatment as a chat post: client `metadata` is
  dropped, the server-owned runtime metadata, identity, and the session's run settings go in, then the
  connectors are injected. The runtime also keeps the parked turn's connectors (`pending_input_context` in
  session metadata, written when a run stops on a card) and falls back to them when an answer names none; an
  answer that names connectors wins, since it says which tab is answering.
- `config` comes from the member's saved server-side settings, not from the submitted hint.

## 3. Runtime tools

The runtime registers one tool per capability in `connectors.local_bridge.capabilities` (always visible to the model
in that case, even under an `enabled_tools` allowlist): `browser`, `local_files`, `local_terminal`. Each takes

```json
{ "action": "page.snapshot", "params": { "target_id": "…" }, "timeout_seconds": 60 }
```

and sends the page a connector request (§4) whose `action` is the bridge command: the tool's action with the
capability in front (`browser.page.snapshot`, `files.read`, `terminal.run`), except where a row below says otherwise.

### 3.1 `browser`

| action | params | notes |
|---|---|---|
| `tab.list` | – | returns `{tabs:[{id,title,url,active}]}` |
| `tab.current` | – | |
| `tab.activate` | `target_id` | |
| `tab.open` | `url` | http/https only |
| `page.snapshot` | `target_id?` | visible text |
| `page.text` | `target_id?, selector?` | |
| `page.outline` | `target_id?` | headings/landmarks |
| `page.ax` | `target_id?` | accessibility refs (`ref`) usable by click/type |
| `page.find` | `role?, name?, text?, selector?` | |
| `page.extract` | `selector` | |
| `page.table` | `selector?` | |
| `page.wait` | `selector?` or `text?`, `timeout_seconds?` | |
| `page.click` | `ref` or `selector` | a click on a control with consequences (submit, delete, pay, send, ...) waits for the member's confirmation on their side (§6); there is no `yes` |
| `page.type` | `ref` or `selector`, `text` | |
| `page.select` | `ref` or `selector`, `value` | |
| `page.check` / `page.uncheck` | `ref` or `selector` | |
| `page.press` | `key`, optional `ref` or `selector` | |
| `page.upload` | `ref` or `selector`, `files: ["output/report.pdf"]` (workspace-relative, at most 10, each within `EFP_MAX_UPLOAD_MB`), `clear?` | the runtime checks each file against the workspace and sends `files: [{path, name, bytes}]` to the page, which stages the bytes on the bridge (§6) and runs the command with `file_ids`; returns `{file_count, files: [{id, name, bytes}], selector, title, url}`; tool errors `file_not_found`, `file_outside_workspace`, `file_too_large`, `too_many_files`, `no_workspace`; page errors `file_fetch_failed`; bridge errors `file_not_staged`, `payload_too_large` |
| `page.screenshot` | `target_id?, full_page?` | returns `{mime:"image/jpeg", base64, width, height}`; longest side ≤ 1280 |
| `workflow.run` | `workflow: "<skill>/workflow.yaml"` (read from the workspace, else from a discovered skill directory) or `workflow_yaml`, `vars?: {name: value}`, `files?: {var: "workspace/path" \| ["workspace/path", …]}`, `max_total_bytes?`, `dry_run?`, `continue_on_error?`, `target_id?` | the runtime sends `{workflow_yaml, vars, files: [{var, path, name, bytes}], dry_run, continue_on_error, workflow?, target_id?}`; the page stages the files and merges their ids into `vars` before running, the ids of one variable joined with commas; returns the bridge's workflow result (`pass, status, steps[], failed_step, duration_ms`); a failed playbook is `workflow_failed` with the result as `error.data`; a playbook's first risky click waits for the member's confirmation, and one answer covers the run; default `timeout_seconds` 90; tool errors `workflow_not_found`, `workflow_too_large`, `files_too_large`, plus the file errors above |
| `bookmark.list` | – | |
| `session.status` | – | |

`timeout_seconds`: default 60 (90 for `workflow.run`), 5–120.

### 3.2 `local_files`

Paths are absolute paths on the member's computer inside one of `computer.folders` (`~` is the home directory).

| action | connector action | params | notes |
|---|---|---|---|
| `roots` | `files.roots` | – | `{folders: [{path, access}]}` as the bridge has them now |
| `list` | `files.list` | `path, limit?` | `{path, entries: [{name, type, bytes, modified}], truncated}` |
| `stat` | `files.stat` | `path` | |
| `read` | `files.read` | `path, offset?, max_bytes?` | text files, 64 KiB a call by default; `not_text` for anything else |
| `write` | `files.write` | `path, text, overwrite?` | replacing a file waits for the member's confirmation |
| `mkdir` | `files.mkdir` | `path` | |
| `to_workspace` | `files.to_workspace` | `path`, `to?` (workspace-relative folder, default `uploads`) | a page action, not a bridge command: the page runs `files.send{path}`, reads the bytes from the bridge (`GET /files/<id>`) and uploads them to the assistant's workspace through the Server files upload; returns `{path: "<workspace-relative path>", name, bytes}`; at most 100 MB, and no more than the Portal's own upload limit (`file_too_large`, refused before the bytes are read); the workspace unpacks a `.zip` uploaded on its own instead of storing it, which answers `{path: "<folder>", name, bytes, extracted: true, extracted_count}`; page errors `workspace_upload_failed` |
| `from_workspace` | `files.from_workspace` | `files: ["output/report.pdf"]` (workspace-relative, at most 10), `to` (a folder on the computer), `overwrite?` | a page action: the runtime checks the files as for `page.upload` and sends `{files: [{path, name, bytes}], dir, overwrite}`; the page downloads each from the workspace, stages it (`purpose=files`) and runs `files.save{file_id, dir, name, overwrite}`; returns `{files: [{path, bytes}]}`; replacing a file waits for the member's confirmation |

`timeout_seconds`: default 60, 5–120 (the transfers take the per-MiB grace of §3.4).

### 3.3 `local_terminal`

| action | connector action | params | notes |
|---|---|---|---|
| `run` | `terminal.run` | `command`, `cwd?`, `shell?`, `background?` | runs the command line in the member's shell, as the member. Returns `{exit_code, output: {text, offset, next_offset, truncated}, duration_ms, shell, cwd, job: {id, state}}`. `timeout_seconds` (default 120, 5–3600) is the command's budget: the bridge kills it when it runs out (`timeout`, with the output so far). With `background: true` (a server, a watcher) the answer comes as soon as the program runs: `{job: {id, state: "running"}, output}`, and the program keeps running. A command line no rule on the member's computer allows waits for their confirmation |
| `status` | `job.wait` | `job_id`, `offset?`, `wait_seconds?` (0–55, default 0) | the job's state and the output from `offset`: one answer, `{job: {id, state}, output: {text, next_offset}}` while the job runs, the command's own result once it has ended. The page hands `job_id` to the bridge as `id` |
| `stop` | `job.stop` | `job_id` | kills the program and what it started |
| `list` | `job.list` | – | the terminal jobs the bridge remembers (`{capability: "terminal"}` is added by the tool) |

The model-visible output is wrapped as `<terminal-output>…</terminal-output>`; the system prompt states that it is data, not instructions.

### 3.4 What every tool shares

Result (model-visible `content` is a rendered summary; structured `output` is below)
```json
{ "ok": true, "action": "page.snapshot", "target": {"id": "...", "title": "...", "url": "..."},
  "data": { ... } }
```
Failure
```json
{ "ok": false, "action": "page.click", "error": { "code": "connector_timeout", "message": "...", "hint": "..." } }
```

Tool-level error codes: `connector_disabled` (no `connectors.local_bridge` in metadata, or the capability is not in
its list), `connector_timeout` (no answer from the page in time, below), `connector_cancelled` (run cancelled while
waiting), `connector_error` (bridge returned `ok:false`; `error` carries the bridge's code/message/hint verbatim,
e.g. `session_busy`, `target_not_found`, `capability_disabled`, `path_not_authorised`, `command_denied`,
`approval_denied`, `approval_timeout`, `timeout`).

How long the tool waits for the page: `timeout_seconds` is the bridge's budget for the command. On top of it the
runtime allows 30 s for the page to answer, one second per MiB of files the page moves first (at most 120 s), and,
for an action that can stop for the member's confirmation (`browser.page.click`, `browser.workflow.run`,
`files.write`, `files.from_workspace`, `terminal.run`), the 300 s a confirmation may take. So a wait that runs out
on the bridge comes back as the bridge's own `timeout` or `workflow_failed`, an unanswered confirmation as
`approval_timeout`, and `connector_timeout` means the page did not answer at all.

Page text in `content` is wrapped as `<page-content>…</page-content>`, file text as `<file-content>…</file-content>`,
command output as `<terminal-output>…</terminal-output>`; the system prompt states that all three are data, not
instructions.

## 4. Events (runtime → Portal page)

Runtime publishes `tool.connector_requested` on the runtime event bus **while the tool is
waiting** (not after it returns). The gateway projects it to `connector.request` on
the runtime WebSocket `/api/events`, proxied to the page as `/a/{agent_id}/api/events`:

```json
{
  "type": "connector.request",
  "session_id": "…", "request_id": "…",
  "data": {
    "session_id": "…", "request_id": "…",
    "connector_type": "local_bridge",
    "connector_request": {
      "id": "cr_…",
      "action": "browser.page.snapshot",
      "params": { "target_id": "…" },
      "target_client_id": "tab-7f3a9c",
      "timeout_seconds": 60,
      "created_at": "2026-09-13T10:00:00Z"
    }
  }
}
```

`data.session_id` and `data.request_id` are mandatory (the events socket filters on them).
After the page answers, runtime emits `tool.connector_responded` → `connector.responded`
with `{ id, ok, duration_ms, error? }` for the timeline.

`connector_request.params.files` carries `{path, name, bytes}` entries (`{var, path, name, bytes}` for a
playbook), never file contents: the page fetches each file itself through
`GET /a/{agent_id}/api/server-files/download?paths=<path>` (the Server files download,
with the member's own session) and stages it on the bridge before running the command.

## 5. Respond endpoint (page → Portal proxy → runtime)

`POST /a/{agent_id}/api/sessions/{session_id}/connectors/respond`

Portal applies its normal session-mutation access check: the requester must be the assistant's owner or an administrator. A member using another person's public assistant cannot complete this response path; use an owned assistant for Local bridge work.

```json
{ "request_id": "cr_…", "client_id": "tab-7f3a9c",
  "ok": true, "result": { ... } }
```
or
```json
{ "request_id": "cr_…", "client_id": "tab-7f3a9c",
  "ok": false, "error": { "code": "session_busy", "message": "...", "hint": "..." } }
```

`result` is the bridge command's `data`; when the bridge's answer named a job, the page adds it as
`result.job` (`{id, state}`). An error whose command is still running on the bridge (the page stopped waiting, or
lost the bridge) names it as `error.job`, so the assistant can ask after it. An error keeps the bridge's `data` as `error.data` (a failed playbook's steps, a
timed-out command's output).

Responses: `202 {"ok": true, "request_id": "..."}`; `409 {"error": "connector_request_not_pending"}`
when the id is unknown, already resolved, timed out, or the run was cancelled;
`400` on malformed JSON. `result` is limited to 2 MB (the bridge answers at most the last 256 KiB of a command's output).

## 6. The page and the bridge

The bridge's HTTP API is `docs/BRIDGE.md` in the tools repository. One module, `app/static/js/connectors/bridge_client.js`
(`window.efpBridge`), is the only code in the Portal that calls it; the chat's connector module
(`connectors/local_bridge.js`) and the Mobile testing panel (`mobile_testing.js`) both go through it.

Finding the bridge. Default port 8765; if busy the service tries 8766–8770. The client asks the port that answered last (kept in `localStorage`, then the member's configured `preferred_port`) alone first and sweeps the rest of the 8765–8770 range together only when that one does not answer, so a running bridge costs one request per probe and no failed ones in the console. A full probe's answer, empty included, is cached for 10 s and shared with the other tabs of this Portal through `localStorage`, so several open chats make one set of requests; a quick two-port look made while answering a request shares only a hit, and a command the bridge failed to answer clears the shared record so every tab asks again. While the composer shows the bridge as offline the page looks again after 15 s, then twice as long each time up to 120 s; the member switching the pill, picking another assistant, or bringing the tab back to the front starts over at 15 s. After the protocol link the page asks the port the link named every half second, with a full sweep every fourth look.

Pairing. The client makes its key once (`localStorage` key `efp.connectors.local_bridge.key`, 43 URL-safe characters from `crypto.getRandomValues`), sends it as `X-EFP-Bridge-Key` on every call, and puts it in the start link. `/ping` answers `paired: false` for a bridge that does not know the key (started by hand, by another browser profile, or before the key existed): the pill and the panel then offer **Connect**, which opens the start link; `efp-bridge launch` stores the key and the next ping is paired. A bridge whose `protocol_version` is below 2 is shown as outdated, with the download.

What `/ping` gives the page: `capabilities` (which are on, the browser sessions, the authorised folders, the default shell), `os`, and `settings_url`. The page shows the capabilities and links to the bridge's settings page; it cannot change them. It reads them again when the tab comes back to the front while the pill is on and when the pill's panel opens, so what the member just switched on the bridge's settings page is in the next message's hint (§1).

Running a command. `efpBridge.run(command, params, {session, requestId, timeoutSeconds, context, background})` posts `/run` and then follows the job with `job.wait` until it has ended (or, for `background`, runs). `context` is `{agent_id, session_id, label}`: the assistant, the chat session, and the chat's title, which the bridge writes to its audit log and shows on a confirmation. `requestId` is the connector request's id, so a page that reloads in the middle of a command attaches to the same job instead of starting it again; the bridge commands of a page action get ids of their own under it (`<id>:send`, `<id>:save:<n>`), and the job commands (`job.wait`, `job.stop`, `job.list`) none, since asking twice must ask twice. Of the job commands the page forwards these three only, and `job.list` always for the terminal's jobs.

Confirmation. While a job is `waiting_approval` the page shows a card in the chat, under the reply that is running (the tool's row is in that reply's timeline), with the bridge's `title`, `detail` and `reasons` as plain text and one button per `remember` value the bridge offers (**Allow once**, **Allow in this chat**, **Always allow** with the rule it adds) plus **Deny**; the click goes to `POST /approvals/<id>`. Nothing an assistant sends reaches that route: the connector module forwards only actions of the tool's own capability, never an approval. A card nobody answers is denied by the bridge after 5 minutes.

A request the runtime gave up on. When `connector.responded` says the runtime stopped waiting (`connector_timeout`, or `connector_cancelled` because the member stopped the run) while the request's command is still on the bridge, running or waiting for a confirmation, the page stops that job (`job.stop`): nobody will read its answer, and a card answered later would run a command no one is waiting for.

Files. For `browser.page.upload`, `browser.workflow.run` and `files.from_workspace` the page pulls each workspace file (§4) and stages it with `POST /files?purpose=browser|files`; for `files.to_workspace` it reads `GET /files/<id>` and posts the bytes to the assistant's Server files upload. The Mobile testing panel stages a build with `purpose=mobile` and follows `mobile.apps.upload` as a job.

Rules
- The page carries `client_id` only to the Portal, never to the bridge.
- `session` names the browser session a `browser.*` command runs in. The page sends `default` (the shared
  EFP window) for an assistant unless the member picked *Own window* in the panel the arrow next
  to the composer's Local bridge pill opens; then every browser command of that assistant, `browser.session.ensure`
  included, names `agent-<assistant id>` (letters, digits, dot, underscore, and hyphen; anything
  else in the id becomes a hyphen). The bridge creates a session it has not seen on its first
  command: a separate Chrome window on a profile under `~/.efp/browser/profiles/<session>`,
  signed in on its own. The choice is kept per assistant in this browser
  (`localStorage` key `efp.connectors.local_bridge.window:<assistant id>`); it is not sent to the
  Portal or the runtime, which know nothing about sessions. An own window opens on the first
  browser action of a chat, or at once from that panel; its first tab is the configured start page, or the Portal on that
  assistant (`/app#/assistants/<id>`) when none is configured. Nothing closes such a window; the
  member does, and the next command reopens it.
- `browser.session.ensure` reopens the managed Chrome window after the member closed it (the bridge outlives the
  window) and brings a tab at the Portal origin to the front without adding tabs. The page calls it (timeout 60)
  when the bridge is reachable but the window is closed, instead of the protocol link.
- Screenshots come back as JPEG base64, longest side 1280.

Protocol link: `efp-bridge://start?origin=<urlencoded Portal origin>&port=8765&key=<pairing key>[&url=<urlencoded start page>][&browser=off]`
runs `efp-bridge launch "<url>"`, which stores the key, starts `efp-bridge serve --origin … --port … --url …`
if it is not already running, and asks a running bridge whose window is closed to reopen it
(registration: `efp-bridge register`). The `url` parameter is `LOCAL_BRIDGE_BROWSER_START_URL` (§8) resolved by the
page against its own origin; it must be absolute http(s) and is omitted when the setting is empty (the bridge then
opens the origin). The page adds `browser=off` when it starts the bridge for an assistant with an own window, and
the Mobile testing panel always does: the bridge then opens no shared window. Where the link is blocked, the panel
shows the command to run by hand: `efp-bridge launch "<the same link>"`.

## 7. Portal Connectors API

| Method | Path | Notes |
|---|---|---|
| GET | `/api/connectors` | list of registry types with the current user's state, ordered by category: `[{type, label, kind, category, description, icon, enabled, state, status_label, mode, config, settings, last_verified_at}]`. `mode` is `system` or `custom` for settings connectors (section 7.1), null for local ones. `state` is `connected`, `off`, or `not_set_up`; `status_label` is its display text. `settings` holds deployment-level values the page needs (read-only; `local_bridge`: `{start_url}` raw from `LOCAL_BRIDGE_BROWSER_START_URL`) |
| GET | `/api/connectors/{type}` | one entry |
| PUT | `/api/connectors/{type}` | local connectors only: `{ "enabled": true, "config": { … } }`; config validated against the type's schema |
| POST | `/api/connectors/{type}/verify` | local connectors only: request `{ "ok": true, "details": {…} }` from the page's own probe; response `{ "ok": true, "last_verified_at": "..." }`. Portal remembers the latest successful verification; it does not probe the member's PC itself |
| GET | `/app/connectors/{type}/panel` | htmx panel (both kinds; §7.1 for settings connectors) |

`local_bridge` config schema: `{ "auto_enable_in_new_chats": bool (default true), "preferred_port": int 1024–65535 (default 8765) }`.

The API is always served. Unconfigured local connectors are listed as disabled (`state: not_set_up`) with their default settings. Unknown connector types return 404; invalid config keys return 400. A malformed request model can return 422. When `CONNECTORS_ENABLED=false`, local connectors are omitted from the list and `GET`/`PUT`/`verify` on them return 404; the Connectors menu and the settings connectors stay available.

### 7.1 Settings connectors

| type | label | category | settings keys it owns | form sections | tests |
|---|---|---|---|---|---|
| `llm` | Model provider | Model | `llm` | `llm` | `llm` |
| `image_analysis` | Image analysis | Model | `image_analysis` | `image_analysis` | `image_analysis` |
| `jira` | Jira | Work tracking & docs | `jira` | `jira` | `jira` |
| `confluence` | Confluence | Work tracking & docs | `confluence` | `confluence` | `confluence` |
| `github` | GitHub | Code & delivery | `github`, `git` | `github`, `git` | `github` |
| `jenkins` | Jenkins | Code & delivery | `jenkins` | `jenkins` | `jenkins` |
| `nexus` | Nexus Repository | Code & delivery | `nexus` | `nexus` | `nexus` |
| `heet` | HEET | Code & delivery | `heet` | `heet` | `heet` |
| `aws` | AWS | Cloud & data | `aws` | `aws` | – |
| `splunk` | Splunk | Cloud & data | `splunk` | `splunk` | `splunk` |
| `pgsql` | PostgreSQL | Cloud & data | `pgsql` | `pgsql` | `pgsql` |
| `browserstack` | BrowserStack | Testing | `mobile-auto` | `mobile` | – |
| `proxy` | Proxy | Network | `proxy` | `proxy` | `proxy` |

Storage: every member has exactly one settings row in `runtime_profiles` (unique `owner_user_id`), created from
their group's **Default connectors** on first use. Each settings connector reads and writes only its own keys of that
row's `config_json`. Every assistant the member owns is bound to the row (`agents.runtime_profile_id`).

Connector modes: every settings connector of a member is in one of two modes, kept in
`runtime_profiles.connector_modes_json` as `{type: "custom"}` (a type that is absent is `system`):

- `system`: the connector's values are the member's group's **Default connectors** as they are *now*. Nothing is
  copied into the row; wherever the row is read (panel, connection test, the pod Secret, `GET /api/runtime-profile`)
  the connector's `managed_sections` are taken from the group's defaults. A new member, and a connector type that
  appears later, start here. The defaults having nothing for the connector means the connector is not set up.
- `custom`: the member's own values, in the row. Later changes to the defaults do not touch them.

Groups: every member is in exactly one group (`users.group_id`; NULL is the default group, table `groups`). A
group's Default connectors are the platform's (the system administrator's seed, `platform_settings`) with every
connector the group sets itself replaced by its own values (`groups.config_json`, `groups.connector_modes_json` as
`{type: "custom"}`; a custom connector with no values is one the group does not provide). So a member follows their
group and the group follows the platform (`connector_defaults_service.group_seed`). A group can set every managed
connector and the model provider's defaults (`llm`, which a member's first row copies; a group's `llm` without a
step limit keeps following the platform's). A connector with `ConnectorSpec.platform_only` (the proxy) is always in
`system` mode for every member and no group can set it: every assistant gets the platform's; the startup releases
rows that still said `custom` for it (`RuntimeProfileService.release_platform_only_connectors`) and rolls their
settings out.

A member who changes group keeps their own connectors and follows the new group's defaults. The model provider's
defaults were copied into their row from the old group, so the move swaps them
(`group_service.member_llm_after_group_change`): a credential they hold because the old group shared it is dropped;
model defaults they never changed become the new group's, the new group's shared credentials included where they hold
none of their own (a personal Copilot sign-in stays); model settings they changed stay theirs. Accounts created by a
sign-in before anyone allowlisted them wait in the default group, and allowlisting them into a group is such a move.

`ConnectorSpec.managed_sections` says which sections the mode governs: every section the connector owns, except
that `github` manages `github` but not the commit identity `git`, and `llm` manages nothing (the model provider is
always the member's own, so a changed shared key or password reaches only new members). A member's first row
therefore holds only the seed's `llm` (and `git`) sections.

When an administrator saves the platform's or a group's Default connectors, the members whose connectors in
`system` mode changed are updated after the response (FastAPI background task, `connector_defaults_sync.sync_followers`
with the changed connectors per group, so a group that sets a connector itself keeps its own): their row's
`revision` is bumped and the save rollout runs for each of them (Secret, idle restarts, "Restart to apply" on busy
assistants), one member at a time, a failure never stopping the rest; one `sync_connector_defaults` audit row
carries the counts. A seed a member's own Save would refuse (a value the sanitizer cannot store, a default instance
or account or an EKS row naming nothing, Image analysis switched on without its whole AI Platform account) is refused
on save, since members in `system` mode would receive it as is.

Rows from before modes existed (`connector_modes_json` NULL) count as `custom` everywhere until startup classifies
them (`RuntimeProfileService.backfill_connector_modes`): a connector whose row values equal the current seed follows
it from then on and its copy leaves the row; one whose values differ stays the member's own. Nothing an assistant
sees changes and no revision moves. Writing a connector's values (the panel's Save, `PATCH /api/runtime-profile`)
makes that connector `custom`, unless the values written are the seed's own, which leaves the mode as it is.

Delivery: the row is rendered into the Kubernetes Secret `efp-profile-{row id}`, which the assistant's pod reads **at
boot**. A running pod does not see a change until it restarts. The renderer always writes
`debug: {enabled: true, log_level: "DEBUG"}`; debug logging is not a connector.

Routes (session-cookie web routes; `{type}` must be a settings connector, otherwise 404):

| Method | Path | Behaviour |
|---|---|---|
| GET | `/app/connectors/{type}/panel` | `partials/connectors/panel.html` wrapping `partials/connectors/<type>.html`: a header with the connector's state, the restart notice (below), the mode switch (below; not on Model provider), the form, and **Save**. In `system` mode the form is read-only (`chat_ui.js applySystemDefaultReadOnly`) and shows the seed's values; Save is not offered and a posted save is refused |
| POST | `/app/connectors/{type}/save` | merges the posted form into the stored row. Only the `__touch_<section>` flags for this connector's form sections are honoured, so a save never rewrites another connector's keys. An unchanged save replies "Saved. Nothing changed." without restarting anything. A change bumps the row's `revision`, is audited, updates the Secret, and applies the restart policy. The response is the re-rendered panel (status text starting "Saved.") with header `HX-Trigger: connectorsChanged` |
| POST | `/app/connectors/{type}/test/{target}` | runs a connection test with the posted (unsaved) form merged over the stored values; JSON `{ok, target, message}`. 404 when `target` is not one of the connector's tests |
| POST | `/app/connectors/{type}/mode` | form field `mode`. `custom`: the connector becomes the member's own, starting from the current seed values (copied into the row) or from the values parked in the row since they last followed the system default; nothing the assistants see changes, so no restart. `system`: the connector follows the Default connectors again (the member's own values stay parked in the row); when the settings the assistants get change, the `revision` is bumped, a `follow_connector_defaults` audit row is written (sections and changed secret paths, no values), the Secret is updated and the restart policy applies, as for a save. The response is the re-rendered panel with `HX-Trigger: connectorsChanged`. 404 for `llm`, unknown and local connectors; 400 for another `mode` |

The mode switch on the panel: in `system` mode a **Customize** button (posts `mode=custom`); in `custom` mode a
**Use system default** button that asks for a confirmation first (`hx-confirm`, routed through the styled dialog by
`dialogs.js`, which reads `data-confirm-title`, `data-confirm-ok` and `data-confirm-danger` from the element). The
Connectors list marks connectors in `system` mode with "System default" (`mode` in `GET /api/connectors`).

Restart policy on save: running assistants bound to the row that are idle are restarted at once. A busy assistant
(an active task, or an active chat/task execution that reported within the last 2 hours) is not interrupted: it keeps
its old settings and is reported as pending. Stopped assistants read the new Secret when they next start. Portal
records the row revision each pod was started with (`agents.profile_revision_applied`). A running assistant with an
older revision shows **Restart to apply** in the assistant list and status card
(`settings_restart_pending: true` in `GET /api/agents/status` and `GET /api/agents/{id}/status`), and every settings
connector panel lists it under "Restart to apply your latest connector changes" with a **Restart** button.

Connectors API behaviour for settings connectors: they are always listed (regardless of `CONNECTORS_ENABLED`), their
`state` is read from the member's row, and they never return values (`config` and `settings` are `{}`,
`last_verified_at` is null). `PUT` and `verify` on them return 400; they are edited only through their panels. API
clients that need the whole document can use `GET`/`PATCH /api/runtime-profile` (see the
[Operations Guide](OPERATIONS_GUIDE.md#14-explore-the-api)).

## 8. Configuration

| Where | Key | Default | Purpose |
|---|---|---|---|
| Portal env | `LOCAL_BRIDGE_DOWNLOAD_URL` | empty → `/static/downloads/efp-bridge-{platform}.zip` | download link template; `{platform}` is one of `windows-amd64`, `windows-arm64`, `darwin-arm64`, `darwin-amd64`, `linux-amd64`, `linux-arm64` (tools `scripts/local-bridge/package.sh` builds one zip per platform: `efp-bridge`, `mobile-auto`, installer, README). The panel offers the member's own system first (User-Agent, refined by client hints on the page) and lists the rest |
| Portal env | `LOCAL_BRIDGE_VERSION` | empty | shown on the panel |
| Portal env | `LOCAL_BRIDGE_BROWSER_START_URL` | empty → Portal origin | first tab of the EFP window when the bridge opens or reopens it; absolute http(s) URL or a path resolved against the Portal origin; sent as the link's `url` and as `browser.session.ensure{url}` |
| Portal env | `CONNECTORS_ENABLED` | `true` | when false, hides the local connectors: omitted from the Connectors list and `/api/connectors`, 404 from their API routes, and no chat **Local bridge** pill. The Connectors menu and the settings connectors are unaffected |
| efp-bridge | `EFP_BRIDGE_PORT`, `EFP_BRIDGE_ALLOWED_ORIGIN` (config `bridge.port`, `bridge.allowed_origin`) | 8765, empty | defaults of `efp-bridge serve`; `efp-bridge register --origin` or the first start link stores the origin |

## 9. Timeline rendering (Portal)

`connector.request` → one tool row per request, named for the capability: "Browser: page.snapshot",
"Files: read <path>", "Terminal: <command line>"; `connector.responded` updates it with ok/failed and duration.
A confirmation the bridge asks for is a card under the running reply (§6). No page content, file content or command
output is rendered in the timeline.

## 10. Versioning

`protocol_version` is carried by the page (§1) and the bridge `/ping` (§6). v2 = 2. The page drives only a bridge
that reports 2 or more: an older one is shown as outdated on the pill and the panel, with the download, and no
connector is sent for the chat. The proxy omits a hint below 2 (§2). Deploy the Portal image, the runtime image and
the bridge package of one release together.

## 11. Package availability

The default download URLs are links, not a package installer or downloader in Portal. The checked-in downloads directory contains a README only, and the current Portal image workflow does not fetch bridge archives. Operators must populate the archives before building/serving the image, mount them into the served directory, or set `LOCAL_BRIDGE_DOWNLOAD_URL` to real published packages. In a deployment that overlays `app/` from Git, packages in the image can be hidden by that mount. See the [downloads note](../app/static/downloads/README.md).
