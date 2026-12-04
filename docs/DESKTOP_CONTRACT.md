# Desktop Contract (Portal ↔ desktop app)

Status: v1. The desktop app runs a member's assistants on the member's own computer. The command-line tools of the
connectors run there too, on that computer's network, and the Portal is where they come from: the member signs the
app in, and the app then reads that member's connector settings in the shape the tools take, and downloads the tools.

This document says what the two sides expect of each other. Portal code: `app/desktop_pages.py` (the pages),
`app/api/desktop.py` (the API), `app/services/desktop/` (sign-in, tokens, the tools' configuration, the downloads).

The Portal's desktop side exists only where the deployment has tools for the app (`EFP_DESKTOP_TOOLS_DIR`, §6).
Without one every address below answers **404**, which the app reports as "this Portal has no desktop support yet".

The app only reads. Nothing here changes a member's settings.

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
`zh-Hans`, `zh-Hant-HK`); without one it is the member's language on the Portal.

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
| `entry` | The program inside an archive; empty means `<name>.exe`. |
| `url` | Where to fetch it. Always on the Portal; the app sends its token nowhere else. |

## 4. Downloads

`GET /api/desktop/tools/{name}` → the file's bytes. Only the names the profile lists exist; any other is `404`.

## 5. What the Portal promises, and what it does not

- A desktop token reads its own member's settings and nothing else, and changes nothing.
- The profile carries credentials, the group's and the platform's defaults included: whoever may sign in on the
  Portal may hold them on their computer. They are not written to the Portal's logs.
- Removing a computer stops the Portal answering it. What the computer already holds stays on it until its app next
  calls the Portal. For a lost computer, change the passwords and tokens too.

## 6. For the deployment

`EFP_DESKTOP_TOOLS_DIR` names a directory of Windows builds, one file per tool: `<tool>.exe`, or `<tool>.zip` for a
tool that is a folder (the app unpacks it and runs `<tool>.exe` inside, wherever it is in the archive). The Portal
offers the files it finds there under the names in `app/services/desktop/catalogue.py` and ignores any other. A file
replaced in place is offered with its new hash at the next request; nothing needs a restart. A directory that is
empty, missing, or holds none of those names is a Portal without a desktop side.

The image has the directory at `/opt/efp-desktop-tools`, and `scripts/prepare-desktop-tools.sh` fills it before the
image is built: it builds the connectors' own tools for Windows from the tools repository and takes the others
(`kubectl`, the AWS CLI, the sign-in helpers) from files the build gives it. [desktop-tools/README.md](../desktop-tools/README.md)
has the details. An image built without the script has no desktop side. The same script fills any other directory
(`--out`), for a deployment that keeps the tools on a volume.

## 7. Adding a connector

1. Its tool's name and one-line description in `TOOL_SPECS`, and the connector in `CONNECTOR_TOOLS`
   (`app/services/desktop/catalogue.py`).
2. Its section in `app/services/desktop/tools_config.py`, as the runtime renders it.
3. The tool in `scripts/prepare-desktop-tools.sh`: among the ones it builds, or among the ones it is given.

The desktop app needs no change for a new connector or a rebuilt tool.
