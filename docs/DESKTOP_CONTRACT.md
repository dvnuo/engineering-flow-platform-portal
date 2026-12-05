# Desktop Contract (Portal ↔ desktop app)

Status: v1. The desktop app runs a member's assistants on the member's own computer. The command-line tools of the
connectors run there too, on that computer's network, and the Portal is where they come from: the member signs the
app in, and the app then reads that member's connector settings in the shape the tools take, and downloads the tools.

The app is of use without a sign-in too, so anyone who can reach the Portal gets it from `/desktop/download`
(§8). What a member adds by signing in is their connectors and tools (§3), the assistant types with their
instructions and skills (§3.3, §10), a look at their apps and tasks (§11), and sharing a conversation (§12).

This document says what the two sides expect of each other. Portal code: `app/desktop_pages.py` (the pages),
`app/api/desktop.py` (the API), `app/services/desktop/` (sign-in, tokens, the tools' configuration, the downloads,
the kits).

The Portal's desktop side exists only where the deployment has tools for the app: built into its image
(`EFP_DESKTOP_TOOLS_DIR`, §6) or pulled from their GitHub release (§9). Without one every address below answers
**404**, which the app reports as "this Portal has no desktop support yet".

The app only reads, but for the conversations a member shares (§12). Nothing here changes a member's settings.

The app runs on Windows (`windows-amd64`) and on a Mac with Apple silicon (`darwin-arm64`); the names are the ones
Go gives a platform. An app that is not the Windows one says which it is with `?platform=<name>` on the three
addresses that depend on it: the profile (§3), a tool's download (§4) and the app's own release (§8). An app that
does not say is a Windows app, so the Windows addresses are what they were before there was a second platform. A
platform the Portal does not know is answered **404**.

## 1. Signing in

Members sign in to the Portal in a browser, usually through the company's identity provider, so the app never asks
for a password. It opens the Portal's approval page in the member's browser and waits on a port of the same computer.

1. The app makes a random secret, the **verifier** (43 to 128 characters of `A-Z a-z 0-9 - . _ ~`), and opens

   `GET /desktop/authorize?challenge=…&state=…&port=…&name=…`

   | Parameter | Value |
   |---|---|
   | `challenge` | base64url of the SHA-256 of the verifier, without padding (43 characters) |
   | `state` | 8 to 128 characters of `A-Z a-z 0-9 - _`, chosen by the app and handed back unchanged |
   | `port` | the port the app listens on, 1024 to 65535 |
   | `name` | the computer's name, shown to the member (at most 120 characters are kept) |

2. A browser that is not signed in is sent to the Portal's sign-in and comes back; the request waits meanwhile in a
   signed cookie that lasts ten minutes. The page then names the computer and says what allowing it means.
3. **Allow** redirects the browser to `http://127.0.0.1:<port>/callback?code=…&state=…`. **Cancel** redirects to the
   same address with `error=denied` and no `code`. The Portal redirects to no other host than `127.0.0.1`.
4. The app trades the code for a token (§2). The code is good for two minutes and for one token, and is worth nothing
   without the verifier, which never left the app.

A request whose parameters are off is answered with a page and status 400, and nothing is redirected.

## 2. The token

`POST /api/desktop/token`, JSON body, no credentials:

```json
{"code": "…", "verifier": "…", "name": "ALICE-PC"}
```

Answer `200`:

```json
{"token": "efpd_…", "user": {"username": "alice", "name": "Alice"}}
```

Anything wrong (an unknown, old or already used code, a verifier that does not match, a member who lost their
access) is answered `400` with `{"detail": "…"}`.

The token is `efpd_` and 43 url-safe characters. The app sends it as `Authorization: Bearer <token>` with every
other call; no cookie signs a desktop app in. The Portal keeps its SHA-256 hash only.

A token ends when

- the app signs out: `DELETE /api/desktop/token` → `204`;
- the member removes the computer on `/desktop/devices` (account menu → EFP Desktop computers);
- the member loses their access to the Portal;
- it has not been used for 30 days.

A call with a token that ended, or with none, is answered **401**. The app then signs itself out and forgets what it
had read. A member has at most 20 sign-ins; the oldest make room.

## 3. The profile

`GET /api/desktop/profile` → `200`, never cached. `Accept-Language` picks the language of the titles (`en`,
`zh-Hans`, `zh-Hant-HK`); without one it is the member's language on the Portal. `?platform=darwin-arm64` asks for
a Mac's tools; the connectors are the same for every platform.

```json
{
  "user": {"username": "alice", "name": "Alice"},
  "settings_url": "/app#/connectors",
  "connectors": [
    {
      "id": "jira",
      "title": "Jira",
      "about": "Read and update issues on one or more Jira sites.",
      "configured": true,
      "source": "member",
      "tools": ["jira"],
      "hosts": ["https://jira.example.com"],
      "config": {"jira": {"default_instance": "main", "instances": [{"name": "main", "base_url": "https://jira.example.com", "rest_path": "/rest/api/2", "api_version": "2", "auth": {"type": "bearer_token", "token": "${EFPD_S1}"}}]}},
      "secrets": {"EFPD_S1": "…"}
    }
  ],
  "tools": [
    {"name": "jira", "about": "…", "hidden": false, "config": true, "size": 16248832, "sha256": "…", "archive": "", "entry": "", "url": "/api/desktop/tools/jira"}
  ],
  "assistant_types": [
    {"id": "…", "name": "Dev", "description": "For work on code.", "icon": "code"}
  ]
}
```

`settings_url` is where a member sets a connector up; a value that starts with `/` is on the Portal.

### 3.1 Connectors

The connectors are the ones the desktop app has tools for, in the order of the Connectors page: `jira`,
`confluence`, `jenkins`, `nexus`, `heet`, `aws`, `splunk`, `pgsql`.

| Field | Meaning |
|---|---|
| `configured` | The member has usable settings for it. `false` leaves `config` null and `secrets` and `hosts` empty. A connector that is switched off on the Portal is not configured. |
| `source` | Whose values these are: `member` (the member customized the connector), `group` (their group's default) or `platform` (the platform's default). Empty when not configured. |
| `tools` | The names of the connector's tools (§3.2). One the Portal has no file for is simply not in `tools` below. |
| `hosts` | The addresses the tools will call, so the app can choose the computer's proxy for them. |
| `config` | The tools' configuration with this connector's section alone, as JSON. The tools read it as their config file (JSON is YAML). No credential is in it: each is a reference, `${NAME}`. |
| `secrets` | The value of each reference. The app hands them to the tool as environment variables. Names match `EFPD_[A-Z0-9_]{1,56}`. |

The values are the member's effective settings, the same ones their assistants in pods get. `config` is what the
runtime renders for a pod (`build_tools_config_json` in the runtime's `src/external_cli/profile_config.py`), done
here by hand in `app/services/desktop/tools_config.py`: **change the two together.** The Portal's differs on purpose
in three things: one connector per answer, credentials set apart, and nothing that only describes a pod (the proxy
the Proxy connector assigns, AWS's kubeconfig path). On the member's computer the tools follow that computer's own
proxy settings.

### 3.2 Tools

| Field | Meaning |
|---|---|
| `name` | The command, and the file name on the Portal (§6). |
| `about` | One line in English for the assistant, which reads it before it picks a command. |
| `hidden` | A helper another tool starts (`adfs-assume`, `saml2aws`); the assistant is not offered it. |
| `config` | The tool reads the connector's `config` and `secrets`. `aws` and `kubectl` do not: they use what `aws-auth` prepared. |
| `size`, `sha256` | Of the download. The app refuses a file that does not match, and fetches again when the hash changes. |
| `archive` | `""` for a program that is one file, `"zip"` for a folder. |
| `entry` | The program inside an archive; empty means `<name>.exe` on Windows and `<name>` on a Mac. |
| `url` | Where to fetch it, with the platform the profile was asked for. Always on the Portal; the app sends its token nowhere else. |

### 3.3 Assistant types

The assistant types in use on the Portal (Administration → Assistant types), in the Portal's own order. A member
starts an agent on their computer from one, and the app then fetches that type's instructions and skills (§10).
`id` is what that address takes; `name`, `description` and `icon` are as the administrator wrote them. The
branches behind a type are the Portal's business and are not sent. An app that knows nothing of assistant types
ignores the field.

## 4. Downloads

`GET /api/desktop/tools/{name}` → the file's bytes, for Windows; `?platform=darwin-arm64` for a Mac. Only the names
the profile lists exist; any other is `404`.

## 5. What the Portal promises, and what it does not

- A desktop token reads its own member's settings, the assistant types and their kits (§10), and the lists of
  that member's own apps and tasks (§11). It changes nothing.
- A kit is the same for every member: whoever may sign in on the Portal may read the instructions and skills of
  every assistant type in use, as their hosted assistants do.
- The profile carries credentials, the group's and the platform's defaults included: whoever may sign in on the
  Portal may hold them on their computer. They are not written to the Portal's logs.
- Removing a computer stops the Portal answering it. What the computer already holds stays on it until its app next
  calls the Portal. For a lost computer, change the passwords and tokens too.

## 6. For the deployment

`EFP_DESKTOP_TOOLS_DIR` names a directory of builds, one file per tool: `<tool>.exe`, or `<tool>.zip` for a tool
that is a folder (the app unpacks it and runs `<tool>.exe` inside, wherever it is in the archive). The Portal offers
the files it finds there under the names in `app/services/desktop/catalogue.py` and ignores any other. A file
replaced in place is offered with its new hash at the next request; nothing needs a restart. A directory that is
empty, missing, or holds none of those names for any platform is a Portal without a desktop side.

Those are the Windows files, in the directory itself. A Mac's are in the folder `darwin-arm64` beside them: a tool
that is one file is `<tool>`, with no ending, and a tool that is a folder is `<tool>.zip` again (the app runs
`<tool>` inside). The app's own files (§8) follow the same rule, and so does every release the Portal pulls (§9):

```text
jira.exe  aws.zip  kubectl.exe  efp.exe  efp.release.json
darwin-arm64/jira
darwin-arm64/aws.zip
darwin-arm64/kubectl
darwin-arm64/efp-darwin-arm64.zip
darwin-arm64/efp-darwin-arm64.release.json
```

The Portal offers a Windows app only what is in the directory itself and a Mac only what is in its folder. A tool
one of them lacks is simply not offered there.

The image has the directory at `/opt/efp-desktop-tools`, and `scripts/prepare-desktop-tools.sh` fills it before the
image is built: it builds the connectors' own tools for Windows from the tools repository and takes the others
(`kubectl`, the AWS CLI, the sign-in helpers) from files the build gives it. [desktop-tools/README.md](../desktop-tools/README.md)
has the details. An image built without the script has no desktop side until an administrator pulls a release
(§9). The same script fills any other directory (`--out`), for a deployment that keeps the tools on a volume. The
script makes the Windows files only; a Mac's come from a pulled release, or are put in `darwin-arm64` by hand.

## 7. Adding a connector

1. Its tool's name and one-line description in `TOOL_SPECS`, and the connector in `CONNECTOR_TOOLS`
   (`app/services/desktop/catalogue.py`).
2. Its section in `app/services/desktop/tools_config.py`, as the runtime renders it.
3. The tool in `scripts/prepare-desktop-tools.sh`: among the ones it builds, or among the ones it is given. And in
   the package the tools repository publishes with its releases (§9), which has its own list.

The desktop app needs no change for a new connector or a rebuilt tool.

## 8. The app itself

The Portal is also where the app comes from: `/desktop/download` offers it to anyone who can reach the Portal,
and an installed app finds a newer build here and updates to it. Neither the page nor the two addresses below
need a sign-in: the app is of use without an account on the Portal, and an app which can no longer sign in still
finds the build that can. The page is there as soon as the deployment has a build of the app or a tool (§6).

`GET /api/desktop/release` → `200`, never cached; `404` when the deployment offers no build for the platform.
That is the Windows build; `?platform=darwin-arm64` asks for a Mac's:

```json
{
  "version": "0.5.0",
  "size": 15728640,
  "sha256": "…",
  "minimum": "",
  "platform": "windows-amd64",
  "url": "/api/desktop/release/efp.exe"
}
```

`GET /api/desktop/release/efp.exe` → the Windows program. `GET /api/desktop/release/efp-darwin-arm64.zip`
→ a Mac's: a zip that holds `efp.app` (`EFP Desktop.app` before 0.10.0; the Portal does not look inside). The download page links to each one the deployment offers, and so
does the EFP Desktop computers page. `/desktop/devices` opened without a sign-in leads to the download page: apps
before 0.7.0 send their user to that address for a newer build, and their user need not be a member.

| Field | Meaning |
|---|---|
| `version` | Two to four numbers with dots. `0.5` and `0.5.0` are the same version. |
| `size`, `sha256` | Of the file at `url`; the hash as lower-case hex. |
| `minimum` | The oldest version this Portal still answers, or empty. |
| `platform` | The platform the build is for. |
| `url` | Where to fetch it, on the Portal. |

What the app does with it:

- It installs a build only when it is for the platform the app runs on, the version is newer than its own, the
  download has that size and hash, and the new program says it is that version. Nothing that is not newer is
  installed, so no app goes back.
- The Portal is trusted for the app's builds as it is for the tools (§9): builds carry no signature, and what the
  Portal offers is what installed apps run.
  An app installs a build by itself only from a Portal it reaches over HTTPS (or on its own computer); with an
  `http://` address it sends the member to the download page instead.
- Apps before 0.9.0 installed only a build signed with a key compiled into them; none was built with one, so they
  send their user to the download page instead, once.

The app says which version it is in `User-Agent: EFP-Desktop/<version>`. With `EFP_DESKTOP_MINIMUM_VERSION` set, an
app that is older, or does not say, is answered **426** with `{"detail": "…"}` on `POST /api/desktop/token` and on
every call that carries a token. The two addresses above keep answering.

For the deployment: `efp.exe` and `efp.release.json`, both from the app's build, pulled from the
app's GitHub release (§9) or put in the tools directory (§6) by `scripts/prepare-desktop-tools.sh`, which takes
them from `DESKTOP_APP_SOURCE`. A statement that does not describe the program beside it (a version, the size, the
hash) is not offered. A `signature` a statement from before 0.9.0 carries is ignored.

A Mac's two files are `efp-darwin-arm64.zip` and `efp-darwin-arm64.release.json`, in the folder
`darwin-arm64` (§6). Its statement also says `"platform": "darwin-arm64"`; a statement that names no platform is
the Windows app's, and one that names another platform than the place it is in is not offered.

Builds before 0.10.0 named the program `efp-desktop` and their files `efp-desktop.exe`,
`efp-desktop.release.json` and `efp-desktop-<platform>.*`. The Portal offers only the names above, so a release
or a tools directory with the old names offers no app; installed apps of any version fetch the build from `url`
and update to it.

## 9. Releases pulled from GitHub

The app and the tools are built by their own repositories' pipelines, and each pipeline publishes a GitHub
release. A system administrator opens `/desktop/releases` (Administration → EFP Desktop releases), sees what the
members get now and what the latest release is, and pulls it. The Portal downloads the release with its own token
and offers it from then on, so a new build of the app or of a tool needs no new Portal image, and no member needs
access to GitHub.

| Kind | Repository | What its latest release holds for Windows | And for a Mac |
|---|---|---|---|
| The app | `EFP_DESKTOP_APP_REPO` | `efp.exe` and `efp.release.json` (§8) | `efp-darwin-arm64.zip` and `efp-darwin-arm64.release.json` |
| The tools | `EFP_DESKTOP_TOOLS_REPO` | `efp-desktop-tools-windows-amd64.zip` | `efp-desktop-tools-darwin-arm64.zip` |

A release need not hold both platforms. One pull takes every platform the release has, and puts each in its place
(§6); a release with neither is refused. One of the app's two files for a platform without the other is a release
that is not whole.

A tools package is a zip with one platform's files as §6 names them (`<tool>.exe` or `<tool>`, and `<tool>.zip`),
none in a folder, and `manifest.json`:

```json
{"version": "v1.4.0", "platform": "windows-amd64", "files": [{"name": "jira.exe", "size": 16248832, "sha256": "…"}]}
```

A manifest that names no platform is a Windows one. A package whose manifest names another platform than its
file name does is refused.

What the Portal does with a release:

- It asks the REST API at `APPS_GITHUB_API_URL` for the repository's latest release, with
  `EFP_DESKTOP_GITHUB_TOKEN` (empty: `GIT_REPO_AUTH_PAT`), and reaches GitHub the way its other GitHub calls do
  (the platform's Proxy connector, else `GITHUB_PROXY_URL`). The files of a release come from another host, by a
  link GitHub signs; the pod must reach that host too. The token is sent to the API only.
- It takes a release whole or not at all, every platform of it. The app: the statement must describe the file,
  which must be a Windows program, or a zip for a Mac. The tools: each tool the Portal knows
  (`app/services/desktop/catalogue.py`) must have the size and the SHA-256 the manifest lists, and a tool that is
  one file must be a program for its platform; what the Portal does not know is left in the package. A release
  that fails a check for one platform changes nothing for any.
- A pulled file is offered instead of the one of the same name and platform in the image's directory (§6). What
  the release does not hold, a tool or a whole platform, is still offered from the image.
- It keeps the release in use and the one before it in `EFP_DESKTOP_RELEASES_DIR`, which belongs on a volume. The
  page's second button goes back to the one before: for a tool, every app downloads the earlier file again at its
  next refresh; for the app, a new download gets the earlier build, and no installed app goes back (§8). With no
  release before it, back is what the image holds, which may be nothing; the release stays, to return to.

Neither the app nor the tools carry a signature: a desktop app runs the build and the tools its Portal offers, so
they are as trustworthy as the repositories they are pulled from and the tokens that write and read them.

## 10. An assistant type's kit

`GET /api/desktop/kits/{id}` → `200`, a zip, for an assistant type the profile lists (§3.3); `404` for a type
that is unknown or no longer in use.

```text
AGENTS.md
instructions/...
skills/...
```

A kit is what a hosted assistant of that type is given when its pod starts:

- `AGENTS.md` and the `instructions` folder of the agent settings repository (`DEFAULT_AGENT_SETTINGS_REPO_URL`,
  under `DEFAULT_AGENT_SETTINGS_REPO_SUBDIR`), at the type's agent settings branch;
- the skills repository (`DEFAULT_SKILL_REPO_URL`, under `DEFAULT_SKILL_REPO_SUBDIR`) at the type's skill branch,
  whole, under `skills/`, without what belongs to the repository itself (what is at its top under a name that
  starts with a dot: `.github`, `.gitignore`).

A type that names no branch uses the Portal's default one. The files are passed on as they are, regular files
only. A file whose name not every computer can write (a colon, a name Windows keeps for a device, a dot at the
end) is left out. Making a skill fit the program that runs it is the app's business, as it is the hosted
runtimes'.

`ETag` names the content: the two commits the kit was made from, and what the Portal takes of them (the
repositories and folders it is set to read). The app keeps the kit it has and asks with `If-None-Match`; `304`
says it is current. A branch that moved is noticed within a minute.

The Portal reads both repositories with its own token and by its own route to GitHub, the ones it reads the
repositories of apps with (`APPS_GIT_AUTH_PAT`, empty: `GIT_REPO_AUTH_PAT`), so no member's computer needs access
to them. A kit that cannot be made (no repository named, a branch that is gone, GitHub out of reach, a download
that is no archive, more than 128 MB or 5000 files) is answered **502** with `{"detail": "…"}`, in words for the
member. The words do not say which repository, branch or account it was: that is in the Portal's log. A kit that
could not be made is not tried again for half a minute, and the Portal makes a few kits at a time: asked for
more, it answers **502** saying it is busy, and the app keeps the kit it has. A pod keeps the kits it built in
its temporary folder, a dozen at most.

## 11. Apps and tasks

Two lists the app shows, with links into the Portal. The app opens an item in the member's browser, where the
member's own session with the Portal decides what they may see and do. A desktop token starts no app and no task.

`GET /api/desktop/apps` → `200`, never cached:

```json
{
  "enabled": true,
  "page": "/app#/apps",
  "apps": [
    {"id": "…", "name": "Mind map", "description": "…", "owner": "Alice", "mine": true, "ready": true, "url": "https://apps.example.com/mindmap/", "page": "/app#/apps/…"}
  ]
}
```

The member's own apps come first, then the ones shared with them, each group by name; at most 100. `ready` says
whether `url` leads anywhere now: the app has a release, is not stopped and is not switched off. `page` is the
app's page on the Portal. A Portal without apps answers `{"enabled": false, "page": "", "apps": []}`.

`GET /api/desktop/tasks` → `200`, never cached:

```json
{
  "page": "/app#/tasks",
  "tasks": [
    {"id": "…", "title": "…", "status": "running", "assistant": "Reviewer", "created": "2026-12-04T08:00:00Z", "updated": "2026-12-04T08:05:00Z", "page": "/app#/tasks/…"}
  ]
}
```

The member's own tasks, newest first, at most 100. `status` is the task's status as the Portal stores it, the
times are UTC, and `page` is the task's page on the Portal.

## 12. Shared conversations

A member signed in to the app can share a conversation as conversations are shared on the Portal: a read-only copy
opened at `/share/{token}`, the page shared sessions use. The conversation is on the member's computer, so the app
sends the copy, and sends it again to bring it up to date. Portal code: `app/api/desktop_shares.py` (the API),
`app/services/desktop/shares.py` (what is kept, and who may open it), `app/share_pages.py` (the page).

`{key}` below is the conversation's id in the app: a letter or digit, then up to 199 letters, digits and `._:-`.
A share is the member's own: one per conversation, and another member's key is another share.

Who may open the link, `scope`:

| `scope` | Who |
| --- | --- |
| `group` (the default) | signed-in members of the owner's group, the owner and system administrators |
| `members` | every signed-in member of the Portal |
| `anyone` | anyone with the link, without signing in; only while the Portal allows such links for shared sessions (`SESSION_SHARE_ANYONE_ENABLED`). Once it does not, such a link serves as `members` |

`GET /api/desktop/shares/{key}` → `200`, never cached. Not shared:

```json
{"shared": false, "group_name": "Payments", "anyone_enabled": true}
```

Shared:

```json
{
  "shared": true, "url": "https://portal.example/share/…", "scope": "group",
  "created_at": "2026-12-05T08:00:00Z", "updated_at": "2026-12-05T08:30:00Z", "message_count": 12,
  "group_name": "Payments", "anyone_enabled": true
}
```

`group_name` is the member's group, for the app to name the first audience; `anyone_enabled` says whether `anyone`
may be picked; `scope` is the audience the page enforces now.

`PUT /api/desktop/shares/{key}` sends the copy and answers as `GET` does. The link of a conversation shared before
stays the same, and its copy is replaced:

```json
{
  "scope": "group",
  "title": "Why the deploy fails",
  "assistant_name": "repo-helper",
  "messages": [
    {"role": "user", "kind": "message", "markdown": "Why?", "timestamp": 1764921600000,
     "attachments": [{"name": "error.png", "file_id": "<sha-256 of the image, hex>"}, {"name": "build.log"}]},
    {"role": "assistant", "kind": "tool", "markdown": "`read` build.log"},
    {"role": "assistant", "kind": "message", "markdown": "Because…", "timestamp": 1764921604000, "model": "github-copilot/gpt-5"}
  ],
  "images": [{"file_id": "<sha-256, hex>", "data": "<base64>"}]
}
```

- A message is `user` or `assistant`; `kind` `tool` is one step of a turn, shown as one line. `timestamp` is
  milliseconds since 1970. The author the page shows is the owner's name for the member's messages and
  `assistant_name` for the assistant's.
- An attachment with a `file_id` is an image of `images`, shown in the message; one without is a name only.
- An image is kept only when its bytes are PNG, JPEG, GIF, WebP or BMP and their SHA-256 is its `file_id`, and only
  when a message shows it.
- Limits: 2,000 messages, 200,000 characters a message, 20 attachments a message, 40 images, 8 MB an image and
  20 MB of images in all, and the whole body within the Portal's upload limit (`EFP_MAX_UPLOAD_MB`).

A copy that cannot be kept is answered **400** with a `detail` the app shows; a body over the upload limit **413**;
`anyone` while the Portal allows no such link **400**.

`PATCH /api/desktop/shares/{key}` with `{"scope": "members"}` changes who may open the link without sending the copy
again, and answers as `GET` does; **404** when the conversation is not shared.

`DELETE /api/desktop/shares/{key}` → `204`: the link stops working and the copy is gone. **404** when the
conversation is not shared.

Sharing, sending again and taking a link back are in the audit log (`share_desktop_session`,
`update_desktop_session_share`, `unshare_desktop_session`). A Portal from before shared conversations answers
these addresses **404**, which the app reports as a Portal that cannot share yet.
