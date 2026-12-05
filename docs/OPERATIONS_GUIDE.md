# Portal Operations and Development Guide

This guide is for someone installing, administering, upgrading, or developing Engineering Flow Platform Portal for the first time. It describes the implementation at Git commit `021baaafdc3f2406540b467596c6ba961ad821d5`, with upload guidance updated for `78701fa`. Screenshots remain captures of `021baaa`. Commands are instructions to run in your own environment, not a claim that your environment has already been deployed or tested.

For illustrated instructions on signing in, creating assistants, chatting, files, tasks, delegations, connectors, and administration, start with the [Beginner Guide](BEGINNER_GUIDE.md). This companion explains what must run behind those screens.

## Contents

1. [Understand what you are installing](#1-understand-what-you-are-installing)
2. [Install locally on Windows](#2-install-locally-on-windows)
3. [Install locally on macOS or Linux](#3-install-locally-on-macos-or-linux)
4. [Create your local configuration](#4-create-your-local-configuration)
5. [Start and verify Portal](#5-start-and-verify-portal)
6. [Run with Docker and persistent storage](#6-run-with-docker-and-persistent-storage)
7. [Connect real assistant runtimes](#7-connect-real-assistant-runtimes)
8. [Deploy to Kubernetes in the right order](#8-deploy-to-kubernetes-in-the-right-order)
9. [Manage sign-in and member access](#9-manage-sign-in-and-member-access)
10. [Configure the runtime image, connectors, repositories, and resources](#10-configure-the-runtime-image-connectors-repositories-and-resources)
11. [Provide the local bridge connector](#11-provide-the-local-bridge-connector)
12. [Monitor workers, logs, and availability](#12-monitor-workers-logs-and-availability)
13. [Back up, upgrade, and recover](#13-back-up-upgrade-and-recover)
14. [Explore the API](#14-explore-the-api)
15. [Develop and test changes](#15-develop-and-test-changes)
16. [Troubleshoot common problems](#16-troubleshoot-common-problems)
17. [Reference documents and source files](#17-reference-documents-and-source-files)

## 1. Understand what you are installing

Portal is the website and control plane. It keeps users, allowlist entries, assistant definitions, each member's connector settings, tasks, delegation rules, and other metadata in its database. An assistant runtime is a separate service that performs AI work and owns its tools, skills, conversations, and workspace files. The browser normally talks to Portal; Portal forwards runtime requests through `/a/{agent_id}/...`.

| Component | What it does | What you need |
| --- | --- | --- |
| Portal | Serves the website, authenticates members, manages assistants and tasks | Python dependencies or the Portal Docker image; a writable database |
| Database | Stores Portal configuration and metadata | SQLite is the supplied default; persist and back up its file |
| Kubernetes | Creates assistant Deployments, Services, and per-member connector-settings Secrets | A working cluster, access credentials, permissions, and storage |
| Runtime image | Runs the EFP runtime for each assistant | An image compatible with the Portal/runtime contract |
| Model provider | Supplies AI inference | Valid GitHub Copilot authorization or deployment-configured AI Platform credentials |
| Runtime storage | Holds assistant workspaces and runtime state | A suitable persistent volume accessible from the runtime pods |
| Connectors | Let assistants use services such as GitHub, Jira, or Confluence | Service-specific credentials and network connectivity |

**A local Portal with `K8S_ENABLED=false` is useful for learning the interface and developing the control plane. It does not create a working AI runtime.** The disabled Kubernetes service can return a simulated `running` status without creating any pod. A green assistant status alone is therefore not proof that chat, skills, files, usage, or task execution work. A healthy runtime and provider are required for those features.

The default source checkout uses SQLite, which Python can access without a separately installed database server. A standalone `sqlite3` command-line program is optional. The supplied dependencies do not include drivers for every other SQL database; changing `DATABASE_URL` alone does not establish support for an untested database backend.

## 2. Install locally on Windows

Use PowerShell. Install Git and Python 3.11 first; Python 3.11 is used by the Dockerfile and CI. A Python virtual environment keeps this project's packages separate from your other projects. Node.js 20 is needed for the JavaScript checks in section 15, not for starting Portal.

Open PowerShell in the parent folder where you want the repository, then run:

```powershell
git --version
py -3.11 --version
git clone --branch master https://github.com/dvnuo/engineering-flow-platform-portal.git
Set-Location engineering-flow-platform-portal
git rev-parse HEAD
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If `py -3.11` is unavailable, install Python 3.11 or use the full path to that interpreter. Do not accidentally use a different Python installation for package installation and server startup. These instructions call the virtual environment's interpreter directly, so changing PowerShell execution policy or activating a script is unnecessary.

If you already have the repository, do not clone inside it. Check for local work before updating:

```powershell
git status --short
git fetch origin master
git log -1 --oneline origin/master
```

For an existing deployed installation, follow section 13 before updating its working copy. For a clean, unused checkout on `master`, `git pull --ff-only origin master` advances it without creating a merge commit. If it fails because branches have diverged, review the changes; do not delete local work to force the update.

Continue with section 4 before running migrations or the server.

## 3. Install locally on macOS or Linux

Use a terminal with Git and Python 3.11 available. On some Linux distributions, the virtual-environment support is packaged separately; install the distribution's Python 3.11 virtual-environment package if `venv` reports that it is missing.

```bash
git --version
python3.11 --version
git clone --branch master https://github.com/dvnuo/engineering-flow-platform-portal.git
cd engineering-flow-platform-portal
git rev-parse HEAD
python3.11 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

If your Python 3.11 executable is named `python3`, use that name to create the environment after checking its version. Subsequent commands still use `.venv/bin/python`. There is no need to install these packages with `sudo`.

For an existing checkout, use the same `git status`, `git fetch`, and clean-checkout precautions described for Windows. Continue with section 4.

## 4. Create your local configuration

All commands in this guide run from the repository root, the directory containing `requirements.txt` and `alembic.ini`. Portal reads a UTF-8 file named `.env` there. Operating-system environment variables override values in that file. Settings are cached in a running process, so restart Portal after changing them.

Use your text editor to create `.env`. On Windows, make sure the filename is `.env`, not `.env.txt`. Start with:

```dotenv
DATABASE_URL=sqlite:///./portal.db
SECRET_KEY=REPLACE_WITH_A_LONG_RANDOM_VALUE
BOOTSTRAP_ADMIN_USERNAME=admin
BOOTSTRAP_ADMIN_PASSWORD=REPLACE_WITH_A_STRONG_UNIQUE_PASSWORD
K8S_ENABLED=false
SSO_ISSUER_URL=
COPILOT_LOGIN_ENABLED=false
PORTAL_USER_ALLOWLIST=
PORTAL_SUPPORT_CONTACT=Your Portal administrator
```

Replace both `REPLACE_...` values before continuing. Generate a random session signing secret with the appropriate command, then paste its output into `SECRET_KEY`:

```powershell
# Windows
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

```bash
# macOS or Linux
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Use a password manager for the administrator password. Quote `.env` values if they contain spaces or characters interpreted by dotenv syntax. Keep `.env` private; the repository's `.gitignore` excludes it. Do not paste it into bug reports or screenshots.

What these settings mean:

| Setting | Explanation |
| --- | --- |
| `DATABASE_URL` | `sqlite:///./portal.db` creates the file relative to the working directory. Starting from another directory can accidentally select another database. |
| `SECRET_KEY` | Signs login sessions and derives each assistant's trust token. Keep it stable across restarts. Changing it invalidates existing session signatures and requires restarting the assistants. Outside `DEBUG` the Portal does not start with the built-in default. |
| `BOOTSTRAP_ADMIN_USERNAME` / `BOOTSTRAP_ADMIN_PASSWORD` | Create the initial administrator after schema migration. The configured administrator is also added to the allowlist. |
| `K8S_ENABLED=false` | Runs the control plane without provisioning real assistant pods. |
| `SSO_ISSUER_URL=` | Leaves company SSO disabled for this local exercise. |
| `COPILOT_LOGIN_ENABLED=false` | Hides external Copilot sign-in for the first local run. This setting controls login, not the runtime's model-provider catalog. |
| `PORTAL_USER_ALLOWLIST` | Optional comma-, semicolon-, or newline-separated usernames to seed on startup. Adding a name here does not create a password account. |
| `PORTAL_SUPPORT_CONTACT` | Contact text or a supported `mailto:`/`https:` link shown to members who lack access. |
| `AVATAR_PHOTO_HOST` | Optional host of the company photo directory, e.g. `https://photos.company.com`. The account button on the rail shows `<host>/casual/square/<first four characters of the username>/<username>.jpg`, fetched by the member's browser; leave it empty to show initials. |

The bootstrap password is not a general password-reset mechanism. If the configured account already exists as an administrator, startup does not replace its password with a new value from `.env`.

For a UI-only development session, you can additionally disable the background workers:

```dotenv
DELEGATION_RULES_WORKER_ENABLED=false
AGENT_TASK_RECONCILE_WORKER_ENABLED=false
IDLE_AGENT_STOP_WORKER_ENABLED=false
```

Do not leave delegation or reconciliation workers disabled when you expect scheduled work and runtime task tracking to operate.

## 5. Start and verify Portal

### Step 1: Create or upgrade the schema

Run migrations **before** starting a local Python server, even for an empty database.

Windows:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic heads
```

macOS or Linux:

```bash
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic current
.venv/bin/python -m alembic heads
```

`upgrade head` applies the repository's migrations. `current` shows the database revision; `heads` shows the latest revision in the checked-out migration files. They should agree after a successful upgrade. The startup schema guard deliberately rejects incomplete schemas; starting Uvicorn is not a substitute for migrations.

### Step 2: Start the development server

Windows:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

macOS or Linux:

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Keep this terminal open. `--reload` restarts the development process when source files change. Use **Ctrl+C** to stop it. Binding to `127.0.0.1` makes this local exercise available only from your own computer.

### Step 3: Confirm the process is available

Open a second terminal. On Windows:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/actuator/health
```

On macOS or Linux:

```bash
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/actuator/health
```

Both endpoints return `{"status":"ok"}`. These are Portal liveness responses, not end-to-end checks of the database, cluster, runtime, model provider, or connectors.

### Step 4: Sign in

Open [the administrator login](http://127.0.0.1:8000/admlogin) and enter the configured bootstrap username and password. The `/admlogin` route always offers the password form to an anonymous visitor, including when external login is enabled. Open [Portal](http://127.0.0.1:8000/app) after signing in.

If port 8000 is already in use, stop the other process or start Portal with `--port 8001` and use port 8001 in all local URLs. The illustrated [Beginner Guide](BEGINNER_GUIDE.md) takes over from this point.

## 6. Run with Docker and persistent storage

This is an alternative to the Python setup. Install and start Docker with Linux-container support. Run the following commands from the repository root; they are single-line commands usable in PowerShell and POSIX shells:

```text
docker build -t efp-portal:local .
docker volume create efp-portal-data
```

Create a private file named `portal-docker.env` with:

```dotenv
DATABASE_URL=sqlite:////app/data/portal.db
SECRET_KEY=REPLACE_WITH_A_LONG_RANDOM_VALUE
BOOTSTRAP_ADMIN_USERNAME=admin
BOOTSTRAP_ADMIN_PASSWORD=REPLACE_WITH_A_STRONG_UNIQUE_PASSWORD
K8S_ENABLED=false
SSO_ISSUER_URL=
COPILOT_LOGIN_ENABLED=false
FORWARDED_ALLOW_IPS=127.0.0.1
```

Replace the secrets. Unlike `.env`, `portal-docker.env` is not covered by the repository's existing ignore rule; keep it outside the repository or add its exact name to your local `.git/info/exclude` before using `git add`. If kept outside the repository, pass its actual path to `--env-file` below.

```text
docker run -d --name efp-portal --restart unless-stopped -p 127.0.0.1:8000:8000 --env-file portal-docker.env -v efp-portal-data:/app/data efp-portal:local
docker logs --tail 100 efp-portal
```

The four slashes in `sqlite:////app/data/portal.db` are intentional: this is an absolute Unix path inside the container. The named volume holds the database even if the container is replaced. The image contains application code; the volume contains data. Do not mount an empty volume over `/app`, which would hide the application.

**The current Docker entrypoint automatically runs `alembic upgrade head` before Uvicorn.** Expect migration output before the server-start message. A migration failure prevents server startup. Back up an existing database before starting a newer image against its volume.

Verify [health](http://127.0.0.1:8000/health) and [administrator sign-in](http://127.0.0.1:8000/admlogin) as in section 5. This example still runs without a real assistant runtime.

Useful lifecycle commands:

```text
docker stop efp-portal
docker start efp-portal
docker logs --follow efp-portal
```

Stopping preserves the container and volume. For an upgrade, replace the container while reusing the named volume only after following section 13. Removing the volume deletes the persisted data. `--restart unless-stopped` restarts the container when Docker restarts, unless you explicitly stopped it.

For a deployment behind a reverse proxy, configure trusted proxy addresses with `FORWARDED_ALLOW_IPS`. The image defaults to `*` because its expected Kubernetes topology places it behind ingress; the local example explicitly limits that trust. Configure HTTPS and the actual ingress routing as part of a network deployment.

## 7. Connect real assistant runtimes

Before expecting an assistant to answer a prompt, arrange all of the following:

1. A reachable Kubernetes API, with Portal authorized to manage the assistant namespace.
2. A suitable runtime image and image-registry access from cluster nodes.
3. Persistent runtime storage and working DNS/networking from Portal to each assistant Service.
4. Reachable agent-settings and skills repositories, with clone credentials if private.
5. A member whose **Model provider** connector has valid authorization, plus any other connectors the test needs.
6. Runtime-to-Portal connectivity when your runtime uses Portal callbacks.

Every assistant runs the EFP runtime, which Portal reaches through the Portal runtime contract on service port 8000; the browser's entry point is Portal, not the runtime Service. See the [runtime contract](PORTAL_RUNTIME_CONTRACT.md) for request and ownership boundaries.

### Portal inside the cluster

Set `K8S_ENABLED=true` and `K8S_INCLUSTER=true`; use the `portal` ServiceAccount and RoleBinding from the manifests. The default assistant service type is `ClusterIP`. Portal resolves assistant Services using cluster DNS on port 8000.

### Portal outside the cluster

Set `K8S_ENABLED=true`, `K8S_INCLUSTER=false`, and `K8S_KUBECONFIG` to a real kubeconfig file readable by the Portal process. A kubeconfig that works on your host is not automatically available inside a Docker container: mount it, along with any separately referenced certificates or credentials, if using Docker.

The computer running Portal must also reach the assistant Services. A normal `ClusterIP` and `*.svc.cluster.local` address are usually unavailable outside the cluster. If using the implemented NodePort path, set `K8S_AGENT_SERVICE_TYPE=NodePort` and `K8S_NODE_IP` to a Kubernetes node IP reachable **from Portal**. It is not the Portal computer's IP unless that computer is also the correct reachable Kubernetes node. Restrict runtime exposure to the trusted network described by the runtime contract.

`K8S_NODE_IP` is read directly from the process environment, so putting it only in `.env` does not work. Set it in the same shell that starts Portal, or supply it through the container environment, then restart Portal:

```powershell
# Windows: replace the example with your reachable Kubernetes node address.
$env:K8S_NODE_IP = "192.0.2.10"
```

```bash
# macOS or Linux: replace the example with your reachable Kubernetes node address.
export K8S_NODE_IP="192.0.2.10"
```

The fallback address detection inspects Portal's host/container, not the cluster's nodes. Also, changing `K8S_AGENT_SERVICE_TYPE` does not convert existing runtime Services; see [the Service troubleshooting steps](K8S_TROUBLESHOOTING.md#3-check-the-runtime-service-and-endpoints) before changing an existing deployment's networking.

Kubernetes initialization errors currently cause the Kubernetes service to fall back to disabled mode. Therefore, validate that a real Deployment and pod were created; merely setting `K8S_ENABLED=true` is insufficient evidence.

## 8. Deploy to Kubernetes in the right order

Use [the Kubernetes deployment guide](../k8s/README.md) and [Kubernetes troubleshooting](K8S_TROUBLESHOOTING.md) alongside this sequence. The checked-in YAML files are examples that require environment-specific changes.

### Step 1: Inspect your context and prerequisites

```text
kubectl config current-context
kubectl cluster-info
kubectl get nodes
kubectl get storageclass
```

Confirm that this is the intended cluster. Arrange an ingress controller, DNS, certificates, registry access, and persistent storage with the cluster administrator. The repository does not install every cluster prerequisite.

The sample Portal namespace is `default`; the assistant namespace is `efp-agents`. If you change these, update the Deployment, Secrets, ServiceAccount, RoleBinding subject, Service, ingress, claims, and internal callback URL consistently.

### Step 2: Prepare storage and access

Review `k8s/efp-efs-pvc.yaml` before applying it. Despite its filename, its supplied volumes use **hostPath**, not an EFS driver. Marking a hostPath volume `ReadWriteMany` does not make data shared between nodes. For production or multiple nodes, provide storage with the access semantics your pods actually need; for a single-node lab, understand which node and disk hold the data.

Portal expects `efp-portal-efs-pvc` in the Portal namespace. Runtime Deployments use the shared claim `efp-agents-efs-pvc` in the assistant namespace, with separate subdirectories for assistants. Verify the storage class, access modes, capacity, permissions, and backup procedure before continuing.

Apply the namespace and permissions first:

```text
kubectl apply -f k8s/namespaces.yaml
kubectl apply -f k8s/service-account.yaml
```

Apply the storage manifest only after adapting it to your environment, then check claims in both namespaces:

```text
kubectl apply -f k8s/efp-efs-pvc.yaml
kubectl get pvc -n default
kubectl get pvc -n efp-agents
```

Claims must become `Bound`. Do not continue treating a `Pending` claim as an application problem.

### Step 3: Configure Secrets and the Deployment

Prepare the Portal and assistant Secret examples through your normal private configuration process:

| Secret | Namespace in the samples | Purpose |
| --- | --- | --- |
| `efp-portal-secret` | `default` | Bootstrap administrator password; optional Portal source-clone and private branch-listing token |
| `efp-agents-secret` | `efp-agents` | Optional settings/skills clone token; optional runtime `EFP_CONFIG_KEY` |
| `efp-profile-{profile_id}` | `efp-agents` | Generated by Portal from a member's saved connector settings (one per member); contains `config.json` and `revision` |

Do not commit live credentials in the sample YAML. Secret existence and Secret references are separate requirements: adding a key to a Secret does nothing until the relevant container references it.

Before applying the Deployment, explicitly configure:

- A non-default `SECRET_KEY` in `efp-portal-secret`. The supplied examples pass it to the Portal container, and the Portal does not start without it (`ALLOW_INSECURE_SECRET_KEY=true` is the temporary way out for an installation that never set one).
- `BOOTSTRAP_ADMIN_PASSWORD` and, if needed, `BOOTSTRAP_ADMIN_USERNAME`.
- `DATABASE_URL=sqlite:////app/data/portal.db` and the correct persistent mount.
- `K8S_ENABLED=true`, `K8S_INCLUSTER=true`, and the correct `AGENTS_NAMESPACE`.
- `PORTAL_INTERNAL_BASE_URL`, for example `http://efp-portal-service.default.svc.cluster.local` with the sample Service port 80.
- Real SSO settings, or an empty `SSO_ISSUER_URL` to disable SSO. The example company issuer, enterprise SSO URL, and GitHub username suffix are placeholders and must be replaced or cleared.
- The runtime image, repositories, storage, resource limits, and provider configuration as described below.

Apply your prepared Secrets before creating pods that depend on them. The sample filenames are:

```text
kubectl apply -f k8s/portal-git-clone/efp-portal-secret.yaml
kubectl apply -f k8s/efp-agents-secret.yaml
```

For private branch discovery in the create-assistant wizard, the Portal main container needs `GIT_REPO_AUTH_PAT`; the example Deployment maps `efp-portal-secret.GIT_TOKEN` to it. Assistant init-container clones read the assistant namespace's token. A token in one namespace does not supply the other namespace's Secret.

### Step 4: Choose one Portal Deployment manifest

Both `k8s/efp-portal-deployment.yaml` and `k8s/portal-git-clone/efp-portal-deployment.yaml` define the same Portal Deployment/Service names. **Choose one and maintain your intended configuration there.** Applying both successively updates the same objects rather than creating two independently configured Portals.

| Deployment manifest | Portal Service type |
| --- | --- |
| `k8s/portal-git-clone/efp-portal-deployment.yaml` | `ClusterIP` |
| `k8s/efp-portal-deployment.yaml` | `NodePort` |

The samples clone source from `GIT_BRANCH=master` and overlay application and migration files on a prebuilt image. Keep `/app/app`, `/app/alembic`, and `/app/alembic.ini` from the same revision. The image supplies installed dependencies, so a new source checkout that changes `requirements.txt` also needs a matching rebuilt image. A moving branch and `latest` image are not reproducible release identifiers; record or pin the release you intend to run.

Validate your prepared manifests without persisting them first:

```text
kubectl apply --dry-run=server -f k8s/portal-git-clone/efp-portal-deployment.yaml
kubectl apply --dry-run=server -f k8s/efp-portal-ingress.yaml
```

Then apply the chosen Deployment and observe startup:

```text
kubectl apply -f k8s/portal-git-clone/efp-portal-deployment.yaml
kubectl rollout status deployment/efp-portal-deployment -n default
kubectl get pods -n default -l app=efp-portal-app
kubectl logs -n default deployment/efp-portal-deployment -c git-clone
kubectl logs -n default deployment/efp-portal-deployment -c portal-container --tail=100
```

Migrations run in the container entrypoint. An existing database must have been backed up **before** this deployment starts. Keep one Portal replica with the supplied SQLite arrangement; do not assume that adding replicas or Uvicorn processes produces a supported high-availability deployment.

### Step 5: Verify Portal before ingress

```text
kubectl port-forward -n default service/efp-portal-service 8000:80
```

While this command runs, use `http://127.0.0.1:8000/health` and `/admlogin`. Port forwarding is useful for initial password-login checks; an SSO callback still needs its registered public origin.

Configure your ingress host and TLS, then apply the adapted ingress manifest. Its backend is the Portal Service. Either Portal Service type above is distinct from `K8S_AGENT_SERVICE_TYPE`, which controls each runtime Service; an in-cluster Portal can use ClusterIP runtimes with either Portal manifest.

For streaming chat and events, preserve long-lived SSE and WebSocket connections through every proxy. The sample ingress has 3600-second read/send timeouts and a `30m` upload allowance; match the application/runtime upload limits when changing them.

### Step 6: Verify one real assistant end to end

1. Sign in and set up the **Model provider** connector using the [Beginner Guide](BEGINNER_GUIDE.md).
2. Create one assistant and start it.
3. Check `kubectl get deployments,pods,services -n efp-agents` and confirm that actual resources appeared.
4. Confirm the assistant pod becomes Ready. Runtime readiness checks use `GET /ready` on port 8000 and require successful boot-time projection of the connector settings.
5. Send a small prompt, wait for a real answer, and confirm that its session reopens.
6. Upload and retrieve a harmless test file; then test a connector-dependent action only after setting up that connector.

A Portal health response, a successful image pull, or a passing unit suite does not replace this live-runtime check.

## 9. Manage sign-in and member access

### Password, SSO, and Copilot login

| Method | Setup | Important behavior |
| --- | --- | --- |
| Administrator/password | Bootstrap settings; `/admlogin` | The account must exist and remain allowlisted. This is also the recovery entry point during external-login outages. |
| Company SSO | `SSO_ISSUER_URL`, public `BASE_URI`, client settings | First successful external sign-in provisions an eligible member. The implementation derives Keycloak-style `/protocol/openid-connect/auth` and `/token` paths from the issuer. |
| GitHub Copilot | `COPILOT_LOGIN_ENABLED=true`, GitHub connectivity, eligible GitHub account | Uses device authorization. First sign-in provisions an eligible member and stores the Copilot token in their Model provider connector. |

Self-service password registration is removed. `GET /register` redirects to `/login`; there is no current `POST /api/auth/register` endpoint. Administrators can create password accounts through the users API when needed. The illustrated User Management workflow primarily manages membership, roles, and access.

For SSO, register the exact callback `<BASE_URI>/auth` with the identity provider. `BASE_URI` is the browser-facing Portal origin, such as `https://portal.example.com`, not the cluster Service URL. Set `SSO_INTERNAL_ISSUER_URL` only when the Portal server must call a different address for token exchange. `SSO_CLIENT_ID` defaults to `webapp`; set `SSO_CLIENT_SECRET` for a confidential client and use the scope expected by your identity-provider setup. `SSO_SCOPE` defaults to `read write`. Keep `SSO_VERIFY_TLS=true` and arrange the appropriate CA trust.

For enterprise GitHub accounts, set `GITHUB_ENTERPRISE_SSO_URL` to your actual enterprise SSO page if members must visit it before authorization. Set `GITHUB_USERNAME_SUFFIX` only when the enterprise suffix must be stripped from GitHub logins to match Portal allowlist names. For example, the suffix `_example` maps `12345678_example` to `12345678`.

`GITHUB_PROXY_URL` and `SSO_PROXY_URL` have three modes: empty honors `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`; `direct` ignores those proxy variables; a proxy URL explicitly selects that proxy. The GitHub call timeout is controlled by `GITHUB_HTTP_TIMEOUT_SECONDS` (default 30).

The connector **Test** buttons probe the model provider, AI Platform for Image analysis, Jira, Confluence, GitHub, Jenkins, Nexus, HEET, Splunk and the proxies from the Portal pod. They verify TLS against the container's system store, Python's `certifi` bundle and `PORTAL_CA_BUNDLE` (a PEM file or a directory of PEM files). When a service or a TLS-inspecting egress proxy presents a certificate from an internal CA, the runtime images usually trust it through their own system store while the Portal does not: Test then reports `TLS certificate verification failed for <host>: self-signed certificate in certificate chain` although the assistant works. Mount that CA into the Portal pod (a ConfigMap or Secret) and point `PORTAL_CA_BUNDLE` at it; the Portal needs no restart beyond the rollout.

### Allowlist and roles

Use **Administration > User Management** to allow members individually or in bulk, assign `user` or `admin`, review their usage, and revoke access. The allowlist name must match the normalized identity returned by sign-in. SSO uses `preferred_username`, with email as a fallback; GitHub uses the login after any configured suffix normalization.

The panel is one table row per member, sortable by any column. Besides the all-time counts (assistants, tasks, delegations) it shows what each member consumed over the selected period (7, 30 or 90 days): runs, chats, the AI-credits estimate, tokens in and out, and the days with any activity. These come from the Portal's `agent_executions` table, which keeps the tokens, credits and model each run reported on its final payload, so they need no assistant to be running; runs made before this version, or by a runtime image that reports no usage, count as zero. Clicking a member's name opens a drawer under the row with that member's credits per day, their models and kinds of run for the period (`GET /api/users/{user_id}/usage?days=30` returns the same). The access filter's **Inactive in period** option lists members with no run in the period, for reclaiming seats. **Export CSV** writes the rows currently shown with the same columns. `GET /api/users/admin-overview?days=30` returns the same numbers. Credits are Copilot's own charge where the runtime reported one (`credits_source` = `copilot_usage`) and the price-table estimate otherwise.

**Administration > Usage** shows the same figures as a page: the period's credits, executions, active members, tokens, failure rate and rework; credits and executions per day; by model and by kind; top members and assistants; quality (durations, failures by model and by kind) and adoption (skills, delegation sources, connectors enabled, time to first chat, join cohorts), with **Export days** / **Export runs** for the CSVs.
Members see their own figures too: the Usage panel of any assistant opens with their credits this month and over the last 30 days across every assistant, and the Context panel shows the month's credits under the Copilot balance (`GET /api/users/me/usage`). `MEMBER_CREDIT_NOTICE_THRESHOLD` sets a monthly guideline; above it both places say so, without blocking anything.

Platform-wide figures come from `usage_daily_rollups`: one row per day, member, assistant, kind and model, recomputed from `agent_executions` by a background worker (`USAGE_ROLLUP_WORKER_*`, hourly for the last three days) and on demand for today and yesterday when the Usage data is read. `GET /api/admin/usage/overview?days=30` returns the totals, the daily series, the breakdowns by model and by kind, the top members and assistants, plus quality (failure rate, durations, rework, budget pauses, cache hit ratio) and adoption (skills, delegation sources, connectors enabled, time to first chat, join cohorts). `GET /api/admin/usage/export.csv?days=30&rows=daily|executions` writes the same period as CSV for a spreadsheet or Splunk. `EXECUTION_RETENTION_DAYS` (365) prunes terminal executions after rolling their days up; the sums stay, the per-run detail goes.

![Portal User Management panel](screenshots/14-user-management.png)

*The User Management interface in the local demonstration installation. The screenshot uses fictional data; it does not show a configured production runtime. See the [Beginner Guide](BEGINNER_GUIDE.md#15-administration) for the illustrated administration walkthrough and screenshot provenance.*

`user` members own and run their assistants. Administrators can manage all assistants and membership. There is no read-only `viewer` role in this version; the migration converts legacy viewers to users.

Every authenticated request checks the active allowlist. Removing access invalidates ongoing access even if a browser still has a session cookie. The API protects the configured bootstrap administrator, the acting administrator's own access, and the last effective administrator from removal or demotion.

Entries in `PORTAL_USER_ALLOWLIST` are reseeded/reactivated on startup. If you permanently revoke a name that is also configured there, remove it from deployment configuration too. The bootstrap administrator is also re-established in the allowlist on startup.

The current session cookie is signed, HTTP-only, SameSite Lax, and long-lived. When `BASE_URI` is an `https://` address and `SESSION_COOKIE_NAME` is left at its default, it is named `__Host-portal_session` and carries `Secure`, so another subdomain can neither read nor replace it; otherwise it keeps the plain name and the Portal warns at startup. Logging out clears the browser cookie; allowlist removal and changing `SECRET_KEY` are separate access controls. State-changing requests that carry the cookie are accepted only from the Portal's own pages (`ORIGIN_GUARD_ENABLED`). Protect public access with the intended HTTPS and trusted-network deployment. The [Kubernetes guide](../k8s/README.md#8-trust-between-portal-assistants-and-other-sites) lists these checks and the upgrade order for the assistant trust token.

## 10. Configure the runtime image, connectors, repositories, and resources

### Runtime image

| Setting | Current default | Purpose |
| --- | --- | --- |
| `DEFAULT_AGENT_IMAGE_REPO` | `ghcr.io/dvnuo/engineering-flow-platform` | Runtime image repository |
| `DEFAULT_AGENT_IMAGE_TAG` | `latest` | Runtime image tag |

New assistants get this image; there is no runtime to choose per assistant. Use `GET /api/agents/defaults` after sign-in to inspect the offered defaults: the image (`image_repo`, `image_tag`), the workspace mount path (`mount_path`, `/workspace`), and the repository, branch, and resource defaults.

The runtime image does not choose a model provider; each member chooses theirs in the Model provider connector. This version's managed providers are **GitHub Copilot** and **AI Platform**. Unknown or legacy provider values are normalized by the provider policy; the authoritative catalog is [llm_catalog.py](../app/contracts/llm_catalog.py).

### Connectors and default connectors

Members set up **Connectors** in Portal: one connector per service (Model provider, Image analysis, Jira, Confluence, GitHub with the Git commit identity, Jenkins, Nexus, HEET, AWS, Splunk, PostgreSQL, BrowserStack, Proxy), plus the local browser. The service connectors are stored together as the member's single settings row (table `runtime_profiles`, one row per member), and every assistant the member owns uses it. There is no longer a way to give different assistants of the same member different settings. The Portal saves and projects these settings into the Secret `efp-profile-{id}`; the runtime owns how its tools use them. Runtime debug logging is always on (`debug.log_level: DEBUG` in the rendered Secret) and is not a member setting.

**Saving a connector restarts the member's idle running assistants.** Portal first synchronizes the member's Kubernetes Secret, then restarts each running assistant that is idle so it reads the new environment at boot. An assistant that is busy (an active task, or an active chat/task execution that reported within the last two hours) is not interrupted: it keeps running with the old settings and shows **Restart to apply** in the assistant list and status card, and every connector panel shows a "Restart to apply your latest connector changes" notice with a **Restart** button per assistant. Stopped assistants pick the settings up at their next start. Inspect the save message for failed restarts. A Secret update alone does not change environment variables in an already running pod.

The administrator's **Default connectors** page (formerly Default Connections; same route `/app/admin/default-connections/panel` and API `/api/admin/runtime-profile-seed`) seeds each new member's connector settings. It can contain connection shapes and shared service/team credentials. Each member's connectors are either in **system default** mode (the connector's values are the current Default connectors and change with them; new members start here for every connector) or **custom** mode (the member's own values, untouched by later seed edits). Members switch a connector between the two on its panel (Customize / Use system default). Saving the Default connectors updates the members who follow a changed connector in the background, after the save response: each affected member's settings revision is bumped, their Secret is re-rendered, their idle assistants restart and busy ones show **Restart to apply**; the outcome is one `sync_connector_defaults` audit row (counts only). A member switching back to the system default is audited as `follow_connector_defaults`. The Model provider is always the member's own, so a changed shared key or password reaches only new members, and the commit identity is never a shared default. The seed is validated on save the way a member's Save is (default instance / account and EKS rows must name existing rows; values the platform cannot store are refused). Treat a seeded credential as shared with every member who follows that connector or whose settings received it.

#### Groups and administrators

Every member belongs to exactly one **group** (Administration → Groups, system administrators only; migration `20261110_0047` creates the **Default** group and puts every existing member and allowlist entry in it, which follows the platform for every connector, so nothing changes on upgrade). A group's Default connectors are the platform's, except for the connectors the group sets itself (Administration → Default connectors, picking the group) or does not provide; its members follow the group's the way they followed the platform's, and **Customize** still makes a connector a member's own. The **Proxy** is the platform's for everyone: no group sets it and no member customizes it (the first startup of this version moves members who had their own proxy onto the platform's and restarts their idle assistants; their audit row is `rollout_member_settings` with reason `proxy_follows_platform`).

Roles: a **system administrator** (`role` `admin`) administers everything, as before. A **group administrator** (`group_admin`) administers their own group: its allowlist (adding new people, and accounts that signed in before anyone allowlisted them), its members' roles up to group administrator, its Default connectors, and its members' usage in User Management. A group administrator cannot see other groups, members' private work, Errors, Usage, Assistant types or the platform's credentials, and cannot move members between groups or make anyone a system administrator. Every allowlist entry names its group: a system administrator chooses one, a group administrator's is their own; the deployment's `PORTAL_USER_ALLOWLIST` and the bootstrap administrator use the Default group.

Moving a member (User Management, the Group column; or tick several rows and use **Move to** in the bar under the table, `POST /api/users/move-to-group` with `user_ids` and `group_id`) makes them follow the new group's Default connectors and restarts their idle assistants; a group administrator who moves becomes a member of the new group; model-provider defaults and shared credentials the old group gave them are swapped for the new group's (see the Connectors contract, 7.1). Deleting a group moves its members and pending allowlist entries to the group you choose. **Public** assistants, tasks and delegations are visible to the owner's group only: a public assistant runs with its owner's connectors, their group's shared credentials included. A system administrator can share an assistant with every group (`POST /api/agents/{id}/share?scope=platform`, visibility `platform`).

`CONNECTORS_ENABLED` now only controls the local connectors (see [section 11](#11-provide-the-local-bridge-connector)); the Connectors menu and the service connectors are always available.

#### Upgrading from multiple profiles

Before this release a member could keep several named runtime profiles ("Connections") and bind each assistant to one. Migration `20260925_0036` collapses them to one per member:

- It keeps the profile bound to the most assistants (ties: the member's default profile, then the most recently updated one) and rebinds all of that member's assistants to it.
- It copies every other profile, with its full configuration, into the table `runtime_profiles_archived` (with `merged_into_profile_id` pointing at the kept row) before removing it from `runtime_profiles`. Nothing is lost; an operator can inspect or hand values back to a member from that table. Downgrading the migration does not restore archived profiles.
- Assistants that were moved to the kept profile keep running on their old settings until they restart; once running they show **Restart to apply**.
- The old Kubernetes Secrets `efp-profile-<archived id>` are left in place. A moved assistant's Deployment keeps referencing its old Secret until the assistant is restarted, which re-renders the Deployment env onto the kept profile's Secret. Delete an archived profile's Secret only after no Deployment references it.

Connector panels and test controls are illustrated in the [Beginner Guide](BEGINNER_GUIDE.md). A connection test checks a specific connection; it is not a full assistant task or evidence that every external service is reachable from every pod.

### AI Platform deployment settings

Members provide their AI Platform username, password, and `usercase`. Operators provide the fixed endpoints and transport settings:

| Setting | Use |
| --- | --- |
| `AI_PLATFORM_CHAT_HOST` | Chat service host |
| `AI_PLATFORM_CHAT_URI` | Chat-completions path; default `/v1/api/v1/chat/completions` |
| `AI_PLATFORM_RESPONSES_URI` | Optional Responses API path; `{usercase}` is substituted from credentials. Empty keeps the runtime on chat-completions. |
| `AI_PLATFORM_IB2B_HOST` / `AI_PLATFORM_IB2B_URI` | Token-service host and exchange path |
| `AI_PLATFORM_TRUST_TOKEN_HEADER` | Header carrying the exchanged trust token; set it to the gateway's required value |
| `AI_PLATFORM_TRACKING_PREFIX` | Correlation/session prefix; default `EFP` |

Without the deployment endpoints, selecting AI Platform and entering credentials is not a complete setup. Check the gateway contract and networking with its administrator.

### HEET deployment setting

Members provide their HEET token and nothing else. HEET is one service, so its address is the deployment's: set `HEET_BASE_URL` to the address of the HEET API, the part before paths such as `/people/v2`. The Portal reads it for the HEET connector's **Test** button and for apps that call HEET; without it both answer that HEET's address is not set. Assistants do not depend on it: the `heet` CLI in the runtime image carries the address itself.

The **Image analysis** connector reads images for the assistants (the `inspect-image` CLI in the runtime image) through the same endpoints: `AI_PLATFORM_CHAT_HOST` with `AI_PLATFORM_CHAT_URI` (chat-completions only, never the Responses path), the token service, the trust-token header and the tracking prefix. Its account is its own (`image_analysis.ai_platform.auth`), separate from the Model provider's, and it works whichever provider a member chats with. Most deployments set one shared AI Platform account for it in **Default connectors**, which every member's connector follows until they choose Customize. Its **Test image analysis** button exchanges the account at the token service and sends one tiny image, along the proxy the Proxy connector assigns to Image analysis.

Apps use the same connector where Apps are enabled. An app's owner turns **Image analysis** on for the app (the app's **Settings**); the app then asks questions about images through the SDK API (`POST /api/app-sdk/v1/images/inspect`) and the Portal itself, not an assistant pod, exchanges the owner's connector account and calls chat-completions with the connector's model, along the proxy assigned to Image analysis. Each call is recorded as a model call of the app and counts against its daily limit (`APPS_DEFAULT_DAILY_CREDITS`, `APPS_DEFAULT_DAILY_TOKENS`). Such a request carries up to four images of 5 MiB, about 28 MB of JSON: the Portal pod holds it in memory while AI Platform answers, refuses a body over 40 MiB unread, and any ingress or proxy in front of `/api/app-sdk/` has to let 28 MB through (the shipped ingress allows `30m`).

### Connector-settings encryption

If `EFP_CONFIG_KEY` is set in the **Portal process environment**, Portal encrypts sensitive values in generated connector-settings (runtime-profile) Secret payloads as `ENC:` values. Runtime pods receive their copy from `efp-agents-secret.EFP_CONFIG_KEY`. Both must have the same key and compatible decryption support.

This setting is read directly from the process environment; unlike the Pydantic settings table, putting it only in the local `.env` file is not sufficient. Supply it through the process launcher or container environment. It encrypts selected fields in the generated Kubernetes payload, **not the entire Portal database**. Protect database backups as credential-bearing data. With the key unset, Secret payload values remain plaintext. Encrypted values without the correct runtime key cause startup failure. Back up the key separately and plan rotation with `efp-profile-*` Secret regeneration and runtime restarts.

### Agent-settings and skills repositories

| Setting family | What it controls |
| --- | --- |
| `DEFAULT_AGENT_SETTINGS_REPO_URL`, `DEFAULT_AGENT_SETTINGS_BRANCH` | Default agent-settings source; initially the `engineering-flow-platform-agents` repository on `master` |
| `DEFAULT_AGENT_SETTINGS_REPO_SUBDIR` | Optional selected subdirectory inside that repository |
| `DEFAULT_AGENT_SETTINGS_ASSET_VERSION` | Rollout marker when tracking the same settings branch |
| `DEFAULT_SKILL_REPO_URL`, `DEFAULT_SKILL_BRANCH` | Default skill package source; initially the `engineering-flow-platform-skills` repository on `master` |
| `DEFAULT_SKILL_REPO_SUBDIR` | Optional package root such as `skills` |
| `DEFAULT_SKILL_ASSET_VERSION` | Rollout marker when tracking the same skills branch |
| `DEFAULT_AGENT_GIT_IMAGE` | Git init-container image; default `alpine/git:latest` |
| `GIT_REPO_AUTH_PAT`, `GIT_REPO_AUTH_USERNAME` | Portal's private branch-listing credentials; default username `x-access-token` |
| `GIT_REPO_LS_REMOTE_TIMEOUT_SECONDS` | Branch-listing timeout; default 12 seconds |
| `K8S_GIT_TOKEN_KEY` | Key used in `efp-agents-secret` for init-container cloning; default `GIT_TOKEN` |

Skills are complete packages, normally `<skill-name>/SKILL.md` plus their scripts, templates, and other resources. Portal provisions the selected tree under `/app/skills`; it does not execute skills itself. Setting `DEFAULT_SKILL_REPO_SUBDIR=skills` selects the repository's `skills/` contents rather than adding an unwanted extra directory layer.

Asset-version values are rollout markers, not Git revisions. Updating a tracked Git branch by itself does not guarantee an existing runtime pod reclones it; use the supported settings/rollout workflow and verify the resulting pod. Runtime source overlays and a separate tools-repository provisioning surface are not provided.

Private business repositories used during an assistant task are checked out by the runtime on demand. Their authorization comes from the member's connector/provider credentials. The broad init-clone `GIT_TOKEN` is not injected into runtime main containers as a general business-repository credential.

### Resource and storage settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `DEFAULT_AGENT_CPU` | `100m` | New assistant CPU request; 100 millicores is one tenth of a core, what an assistant that waits needs |
| `DEFAULT_AGENT_MEMORY` | `512Mi` | New assistant memory request |
| `DEFAULT_AGENT_CPU_LIMIT` | `2` | Runtime CPU ceiling; empty disables this limit |
| `DEFAULT_AGENT_MEMORY_LIMIT` | `2Gi` | Runtime memory ceiling; exceeding it can cause OOMKilled |
| `DEFAULT_AGENT_EPHEMERAL_STORAGE` | empty | Local-disk request (writable layer, `/tmp`, logs; not the workspace volume); empty leaves it unset |
| `DEFAULT_AGENT_EPHEMERAL_STORAGE_LIMIT` | empty | Local-disk ceiling; a pod that writes more is evicted with that reason; empty leaves it unset |
| `EFP_SHELL_MEMORY_GUARD_PERCENT` | empty | Handed to assistant pods when set. The runtime stops a command that is about to push the assistant past its memory limit once this share of the limit is in use; `0` switches that off; empty keeps the runtime's default (90) |
| `EFP_SHELL_CAPTURE_MAX_BYTES` | empty | Handed to assistant pods when set. Bytes of each output stream the runtime holds for one command; empty keeps the runtime's default (8 MiB) |
| `DEFAULT_AGENT_DISK_SIZE_GI` | `20` | Initial disk-size setting; not a per-assistant filesystem quota |
| `K8S_STORAGE_CLASS` | `local-path` | Storage class used if Portal creates the shared runtime claim |
| `K8S_PVC_ACCESS_MODES` | `["ReadWriteOnce"]` | JSON array of access modes used for claim creation |
| `AGENTS_NAMESPACE` | `efp-agents` | Assistant object namespace |
| `AGENTS_VOLUME_SUB_PATH_PREFIX` | `efp-agents` | Prefix for assistant paths on the shared volume |
| `EFP_MAX_UPLOAD_MB` | `25` | Portal attachment/workspace upload ceiling |
| `EFP_CHAT_UPLOAD_EXTENSIONS` | `pdf,docx,xlsx,csv,txt,log,pptx,zip,md,yaml,yml,json,xml,doc,dot,xls,png,jpg,jpeg,jpe,jfif,tiff,webp,bmp` | Chat attachment extension allowlist; separate from workspace file uploads |
| `EFP_CHAT_VISION` | `false` | Whether the chat model is sent images. Off, no chat provider gets image parts (GitHub Copilot and AI Platform alike): attached images are read through the Image analysis connector, else Productivity Suite. On (`1`, `true`, `yes`, `on`), Portal writes `EFP_CHAT_VISION=1` into every assistant pod and the runtime inlines images into the chat request whatever the provider. For a deployment whose chat models accept images; members have no control for it. Running assistants pick up a change when they restart |
| `EFP_APPIUM_INSPECTOR_DIR` | `/opt/appium-inspector` in the image | The Appium Inspector web build Portal serves at `/inspector/`; empty or missing turns the hosted Inspector off |
| `EFP_DESKTOP_APP_REPO` | `dvnuo/engineering-flow-platform-desktop` | The repository, as `owner/name`, whose latest GitHub release a system administrator pulls the desktop app from on `/desktop/releases` (Administration → EFP Desktop releases). The release holds `efp-desktop.exe` and `efp-desktop.release.json` for Windows, and `efp-desktop-darwin-arm64.zip` and `efp-desktop-darwin-arm64.release.json` for a Mac; one pull takes every platform the release has. See the [Desktop Contract](DESKTOP_CONTRACT.md), section 9. |
| `EFP_DESKTOP_GITHUB_TOKEN` | empty | The token that reads the releases of the two repositories, through the REST API at `APPS_GITHUB_API_URL`. Empty uses `GIT_REPO_AUTH_PAT`. It needs read access to the repositories' contents and nothing more; it is sent to the API only, never to the host the files are downloaded from. |
| `EFP_DESKTOP_MINIMUM_VERSION` | empty | The oldest desktop app this Portal still answers, such as `0.5.0`. An older one, or one that does not say its version, is answered 426 on everything that needs a sign-in and told to update; `/api/desktop/release` stays open so that it can. Empty answers any version. Set it when a change to the [Desktop Contract](DESKTOP_CONTRACT.md) leaves older apps behind |
| `EFP_DESKTOP_RELEASES_DIR` | `data/desktop-releases` | Where pulled releases are kept: the one in use and the one before it, for the app and for the tools. It belongs on a volume, so that a release outlasts the pod and every pod reads the same one; the default is on the data volume of the example Deployments (`/app/data`). A pulled file is offered instead of the one of the same name in `EFP_DESKTOP_TOOLS_DIR`. Empty turns pulling off. |
| `EFP_DESKTOP_TOOLS_DIR` | empty; `/opt/efp-desktop-tools` in the image | Directory of the tools the desktop app downloads, one file per tool: `<tool>.exe`, or `<tool>.zip` for a tool that is a folder (`jira`, `confluence`, `jenkins`, `nexus`, `splunk`, `pgsql`, `heet`, `aws-auth`, `aws`, `kubectl`, and the helpers `adfs-assume` and `saml2aws`). Those are the Windows files; a Mac's are in the folder `darwin-arm64` inside it, as `<tool>` or `<tool>.zip`, and the app's own files sit with the tools of their platform ([Desktop Contract](DESKTOP_CONTRACT.md), section 6). Empty, missing, or with no tool in it and none pulled turns Portal's desktop side off: its pages and `/api/desktop/...` answer 404. `scripts/prepare-desktop-tools.sh` fills the image's directory before the build ([desktop-tools/README.md](../desktop-tools/README.md)). With a tool there, `/desktop/download` offers the app to anyone who can reach the Portal, without a sign-in, and a member can sign the desktop app in: it then reads that member's connector settings, credentials included, to run the tools on their computer, the instructions and skills of the assistant types, and the lists of the member's apps and tasks; see the [Desktop Contract](DESKTOP_CONTRACT.md). A file replaced in place is offered at once, with no restart |
| `EFP_DESKTOP_TOOLS_REPO` | `dvnuo/engineering-flow-platform-tools` | The repository, as `owner/name`, whose latest GitHub release the connectors' tools are pulled from. The release holds one package for each platform: `efp-desktop-tools-windows-amd64.zip` and `efp-desktop-tools-darwin-arm64.zip`. |
| `EFP_MOBILE_DEFAULT_NETWORK` | empty (public) | The network recordings use when neither the administrator's Default connectors (BrowserStack > Advanced > Network, which every member following the system default records with) nor the member's own BrowserStack connector chooses one: `private-managed` when the apps live on the private network (the member's computer then starts BrowserStack Local for each recording) |

An empty CPU or memory request leaves that request unset. Set requests at or below their limits. Resource requests influence scheduling; they do not themselves reserve a separate machine for each assistant.

The defaults are sized for assistants that wait most of the time and work in bursts. The request is what the scheduler sets aside whether or not the assistant is doing anything; a node counts as full when the requests on it add up, however little its pods use. A waiting runtime uses almost no CPU, and CPU can be shared, so the CPU request is small and the CPU limit is twenty times that: a build or a test run uses the cores the node has free, and when several assistants are busy at once each gets a share in proportion to its request (equal shares, with equal requests) instead of being throttled at one core while the node idles. Memory is different: a pod cannot be made to give memory back, so a node that hands out more than it has evicts pods. The memory request therefore stays at what a working runtime holds, and the memory limit is left where it was; raise `DEFAULT_AGENT_MEMORY_LIMIT` when builds are stopped at the limit and the nodes have the memory (see the readings below). Idle assistants are stopped after an hour (Background workers below), which frees both what they requested and what they held.

A changed request default applies to assistants created afterwards: each assistant stores the requests it was created with. Limits are deployment-wide and apply to every assistant the next time it starts.

#### Reading an assistant's resources

The assistant's details panel shows, under Resources, what the running pod is actually allowed and doing:

| Line | Source | Meaning |
| --- | --- | --- |
| Reserved | pod requests | What the scheduler sets aside for the assistant. The three pills above it show the same request values and the disk setting. |
| Limit | pod limits | The ceiling. A runtime that needs more memory than this is killed and restarted; CPU above the limit is throttled. |
| In use now | metrics API | Live CPU and memory of the runtime container, with the share of the limit. |
| Restarted N times | container status | Restarts of the runtime container in the current pod. |
| Last restart | container status, evicted pod | The reason for the last restart: out of memory (`OOMKilled`), an unexpected exit with its code, or an eviction by the node. |

"In use now" needs two things the Portal does not create: metrics-server in the cluster, and read access to `metrics.k8s.io` pods for the Portal's service account (the rule is in `k8s/service-account.yaml`; apply it to an existing installation). Without either, that line says the cluster does not report usage and everything else still shows. An assistant that started less than five minutes ago and has not been measured yet has no usage line: metrics-server needs two looks about a minute apart. A stopped assistant has none either. The reading is requested while a member has the details open, not by the sidebar's status polling, and is cached for a few seconds; starting, stopping or restarting the assistant from the Portal drops the cached reading. The panel does not refresh itself while it stays open. Each of the two cluster calls behind the reading is bounded (3 seconds to connect and 5 to answer per attempt, about 20 seconds with the client's retries), so a cluster or metrics API that does not answer leaves part of the panel empty and holds nothing else up for longer than that.

What to do with a reading:

- **Out of memory at the limit**: the workload needs more than `DEFAULT_AGENT_MEMORY_LIMIT`, or a command in it does. Raise the limit only with node capacity in mind.
- **Restarts or moves well below the limit**: the node ran short. Requests far below limits let the scheduler place more assistants on a node than it can hold when several are busy; the node then evicts the pods furthest above their request. Bringing `DEFAULT_AGENT_MEMORY` closer to the limit trades density for stability.
- **Moved because of disk**: commands writing outside the workspace (`/tmp`, package caches) fill the node's disk. `DEFAULT_AGENT_EPHEMERAL_STORAGE` and `DEFAULT_AGENT_EPHEMERAL_STORAGE_LIMIT` bound that per assistant; a pod over its limit is evicted with a message naming the limit, instead of the node choosing a victim. The panel words every eviction as the machine running short; the cluster's own message, shown under that line, says which of the two it was.

A changed default reaches an existing assistant the next time it is started, restarted or edited, when the Portal renders its pod template again; nothing is restarted at the moment the setting changes.

The code uses the shared claim `efp-agents-efs-pvc`; if it already exists, assistant creation does not resize it to a new assistant's disk setting. Defaults also do not automatically mutate every existing assistant or resize an existing claim. New assistants use `/workspace`; the presence of `DEFAULT_AGENT_MOUNT_PATH` in the settings class does not make it an effective creation override in this revision. Workspace files survive assistant runtime deletion on the shared volume, but deletion removes the Portal assistant and related runtime objects; retained files are not a complete recoverable assistant record. Prefer Stop for a temporary pause.

The image bundles the Appium Inspector web build at build time with curl alone: a `curlimages/curl` stage downloads the `appium-inspector-plugin` package tarball and the Python image copies its `dist-browser` folder. Point it at a reachable registry with `--build-arg NPM_REGISTRY=https://nexus.example.com/repository/npm-proxy` (the tarball path is `<registry>/appium-inspector-plugin/-/appium-inspector-plugin-<version>.tgz`), or at the tarball anywhere with `--build-arg APPIUM_INSPECTOR_URL=...`; curl honors the `HTTPS_PROXY`/`NO_PROXY` build arguments, `--secret id=netrc,src=$HOME/.netrc` supplies a login, and `--secret id=cacert,src=corporate-ca.pem` a private CA (BuildKit is required). An empty `APPIUM_INSPECTOR_VERSION` leaves the Inspector out and members record with the desktop Inspector; any other failure fails the build rather than shipping an image without it. For a Portal run outside the image, point `EFP_APPIUM_INSPECTOR_DIR` at the `dist-browser` folder of that tarball. Portal only serves its static files: the Inspector runs in the member's browser and talks to the local bridge on their computer.

Increasing the upload ceiling requires matching the Portal setting, the runtime's effective limit, and every ingress/proxy limit. The lowest enforced limit wins. Portal now injects `EFP_MAX_UPLOAD_MB` and the normalized `EFP_CHAT_UPLOAD_EXTENSIONS` into assistant pod environments. After changing deployment configuration, restart Portal and recreate or roll out affected runtime pods through the supported lifecycle controls; refresh browser pages and verify the effective pod values and runtime support. Existing pod environments do not update automatically.

### Chat attachment policy

`EFP_CHAT_UPLOAD_EXTENSIONS` controls the chat file picker, the browser's checks, and the Portal upload proxy. It uses filename extensions, case-insensitively; MIME types alone do not grant admission. Use a comma-separated list such as `pdf,docx,xlsx,csv,txt,log,pptx,zip,md,yaml,yml,json,xml`. Leading dots are optional, duplicates are removed, and an empty or entirely invalid value restores the default list rather than disabling uploads. Files without an extension are rejected.

The default list is what Productivity Suite accepts plus the text formats: the documents and text the runtime parses for the chat model (`pdf,docx,xlsx,pptx,csv,zip` and the text formats), and the formats it only stores and lists to the assistant: images (`png,jpg,jpeg,jpe,jfif,tiff,webp,bmp`) and the office formats it cannot parse (`doc,dot,xls`). The chat model cannot see images, whichever provider it is (unless `EFP_CHAT_VISION` is on): the assistant reads an image through the Image analysis connector when that is set up, and otherwise analyzes it through Productivity Suite in the member's browser, which is also the only route for `doc,dot,xls`. A deployment with neither the Image analysis connector nor Productivity Suite removes the entries nothing can read. A configured list replaces the default list; preserve the existing entries you still want. Known image MIME types are added to the picker automatically; there is no separate MIME allowlist setting.

Runtime compatibility still matters: supported documents are parsed to text, ZIP files provide a listing and readable text entries, and other allowed extensions are treated as text using the encodings supported by the runtime. Adding a binary extension to the allowlist does not supply a parser. Test an allowed document with the deployed runtime, check the composer's extraction result, and ask a simple question about its contents. For a newly enabled image type, test it with the Image analysis connector set up as well (or, with `EFP_CHAT_VISION` on, with a chat model that accepts images). The workspace **Files** upload workflow is separate from this chat allowlist.

Transcript attachment links preserve the runtime's inline/download choice, but the Portal forces active markup such as HTML, SVG, and XML to download. An older runtime without the chat attachment API produces an explanatory upload error; update its image and restart the assistant.

### Mobile scenario testing

The flow in the in-app help topic *Mobile scenario testing* keeps BrowserStack
traffic off Portal and the assistant pods: recording runs on the member's
computer and test runs in Jenkins. These pieces must be current:

- **The local bridge package** (the tools repository's `efp-bridge`, with
  `mobile-auto` next to it) on each tester's computer, installed from
  Connectors > Local bridge. The Mobile testing panel calls it on 127.0.0.1; it
  starts and holds the recording device, uploads builds, and proxies Appium
  Inspector's WebDriver traffic. That computer needs to reach
  `api-cloud.browserstack.com` and `hub-cloud.browserstack.com` on 443,
  directly or through its proxy settings.
- **A Jenkins job** from the `Jenkinsfile` of the mobile test repository
  (engineering-flow-platform-mobile-test, or the team's copy of it), which
  holds the plain Python test project the assistant exports (behave features,
  step definitions, segment modules; it runs without EFP). The job needs
  Python 3.9+ and a PyPI index on its agent, a BrowserStack credential, the
  test accounts' passwords as Jenkins credentials, and the Cucumber Reports
  plugin for the report; the repository's README lists the setup and the
  parameters.
  Members connect Jenkins and GitHub in Connectors; the assistant pushes a
  branch, starts the job on it, follows its `EFP-MATRIX` console lines for
  the live matrix, and downloads the evidence.
- **Assistant runtime images** with a `mobile-auto` that has
  `inspector import`, `test export`, `test annotate`, and
  `locate --recording` / `--source` (the tools repository's
  `feat/mobile-scenario-testing` work). These are file-only; pods need no
  BrowserStack egress.
- **Skills** `design-mobile-scenarios`, `record-mobile-segment`,
  `generate-mobile-scripts`, `run-mobile-scenarios`, and
  `maintain-mobile-automation-tests` on the `qa` branch of the skills
  repository (and on `master`, the full library), with the QA persona and
  instructions on the `qa` branch of the agents repository.
- **Portal**: the bundled Appium Inspector (`EFP_APPIUM_INSPECTOR_DIR`) for
  recording without installing anything else.
- **Jira**: a delegation with the *Jira Status Change* source (for example
  *Ready for Test*) and the `design-mobile-scenarios` skill starts the flow.

Migration `20260928_0037` seeds the **QA Assistant** type next to Business,
Dev, and Ops: icon `flask-conical`, agents and skills branch `qa`. Create
both `qa` branches before deploying it; an assistant created from
a type whose branch is missing fails to start with "connection settings aren't
ready". The migration leaves alone a type an administrator already named *QA
Assistant*, and an administrator can repoint or retire the type in
Administration like any other. Recording uses the member's own BrowserStack
connector and works only on assistants the member owns.

### Capability alignment

`RUNTIME_CAPABILITY_CATALOG_SNAPSHOT_JSON` optionally supplies a compatibility snapshot. Missing or invalid input falls back to local seed mappings; that fallback does not prove a real runtime has every capability. See the [productization notes](PHASE5_PRODUCTIZATION.md) for the snapshot structure and use the runtime-capability API to inspect or refresh deployed information.

## 11. Provide the local bridge connector

`CONNECTORS_ENABLED=true` offers the local connectors. Setting it false hides them: they disappear from the Connectors menu and `/api/connectors`, their API routes return 404, and the chat **Local bridge** pill is not rendered. The Connectors menu itself and the service connectors (Jira, GitHub, and the rest) stay available. Local bridge preferences belong to each member and are stored separately from their service connector settings (`user_connectors`, not the pod Secret). The connector uses a program on that member's computer, `efp-bridge`, plus a relay in the open Portal browser tab. The bridge has four capabilities: browser automation in a managed Chrome window and the Mobile testing panel's BrowserStack devices (both on after an install), files in folders the member authorises, and command lines in the member's shell (both off until the member switches them on). Each is switched on or off on the bridge's own settings page on the member's computer; neither the Portal, nor an administrator through it, nor an assistant can change them, and the Portal has no setting for them.

The Portal repository does not build or bundle every platform's bridge binary. Supply the packages described in [the download directory guide](../app/static/downloads/README.md) (`efp-bridge-{platform}.zip`), or set `LOCAL_BRIDGE_DOWNLOAD_URL` to a download URL. The optional `{platform}` placeholder expands to `windows-amd64`, `windows-arm64`, `darwin-arm64`, `darwin-amd64`, `linux-amd64`, or `linux-arm64`.

Apps can use the same bridge where Apps are enabled. An app's owner turns **Local bridge** on for the app (the app's **Settings**, in the list of what the app may use); the Portal keeps the switch (`local_bridge` in `apps.connectors_enabled`), tells the app host with the app's record (`"local_bridge": true`), and answers it to the app's server in `GET /api/app-sdk/v1/app`. Nothing else of it passes through the Portal: the app's pages, served from the apps address, talk to the bridge on the visitor's own computer, and each visitor is asked once in a dialog on the app's page, whether or not they ever open the Portal. It is not on the Portal's permission page of an app that uses each person's own connectors. `CONNECTORS_ENABLED=false` turns it off for every app as well: the switch is no longer offered or accepted, and the host and the SDK are told it is off whatever an owner chose before. Both switches work through the apps' shared browser library, which then asks nobody and connects to nothing; neither reaches into a visitor's computer, where what that person allowed stays in their bridge until they remove it in the bridge's settings. Every app is served from the one apps address, so a browser and the bridge cannot tell two apps apart: the owner's switch and the visitor's answer are an agreement between the apps the organisation runs, not a wall between them. Three things have to line up for a visitor to get in with one click: a bridge build that knows apps, a download address the app host can link (its `EFP_HOST_BRIDGE_DOWNLOAD_URL`; empty uses `/static/downloads/efp-bridge-{platform}.zip` on this Portal, so set it to the same value as `LOCAL_BRIDGE_DOWNLOAD_URL` when that is set here: an `http(s)` address, or a path on this Portal that starts with `/`), and, to spare members a question from their own computer, bridge packages built with the apps address (`package.sh --apps-site <APPS_PUBLIC_BASE_URL>` in the tools repository).

`LOCAL_BRIDGE_VERSION` provides the displayed package version. `LOCAL_BRIDGE_BROWSER_START_URL` selects the first browser tab; it can be an absolute HTTP(S) URL or a path such as `/app` resolved against Portal's origin. Empty uses the Portal origin.

Verify a package download for each operating system you support, then follow the illustrated member setup and **Test connection** action in the [Beginner Guide](BEGINNER_GUIDE.md#14-connect-your-local-bridge). The test runs in the member's browser against the local bridge; `/api/connectors/local_bridge/verify` records the reported outcome rather than making a server-side loopback request.

Protocol version 2 of the bridge is not compatible with version 1: deploy the Portal image, the runtime image and the bridge package of one release together. A member whose bridge is older sees it reported as outdated on the panel and the composer pill, with the download, and their chats send no connector until they install the current package.

The default bridge port is 8765. The page can discover ports 8765-8770 and the member's preferred port. The bridge accepts its configured Portal origin; a changed Portal address may require restarting it with the new origin. It also answers only a browser it was paired with: the page keeps a key per browser profile and hands it over in the `efp-bridge://start` link, so a bridge started by hand, or from another browser, shows **Connect** until the member clicks it (or runs the `efp-bridge launch "<link>"` command the panel shows, where the link is blocked). The bridge writes every command it runs to `~/.efp/bridge/logs/audit.log` on the member's computer; the Portal keeps no copy. A compatible Chromium browser, permitted local-network access, and the separate EFP Chrome window are part of the working setup. A running loopback service alone does not prove that its Chrome window is available.

During interactive chat, runtime connector events reach the originating Portal tab, which calls the local bridge and relays responses. Keep that tab open and use an assistant the member owns or can administer. This is not an unattended bridge for background tasks or timers, and runtimes do not directly connect to the member's `127.0.0.1`. A command that needs the member's say (a command line no rule of theirs allows, a risky click, a file about to be replaced) waits on the bridge while a card in the chat asks; only the member's click in that tab answers it, and an unanswered one is refused after five minutes. See [the connector contract](CONNECTORS_CONTRACT.md) for request metadata, origin checks, event transport, and access rules.

## 12. Monitor workers, logs, and availability

### Background workers

Workers run inside the Portal process and start at application startup. They are not separate Kubernetes Jobs in the supplied deployment.

| Worker | Defaults | Responsibility |
| --- | --- | --- |
| Delegation rules | `DELEGATION_RULES_WORKER_ENABLED=true`; interval 15 seconds; lock lease 120 seconds | Polls eligible sources/schedules and processes delegation rules |
| Task reconciliation | `AGENT_TASK_RECONCILE_WORKER_ENABLED=true`; initial delay 30 seconds; interval 5 seconds; batch size 50 | Reconciles Portal task state with runtime execution state |
| Idle assistant stop | `IDLE_AGENT_STOP_WORKER_ENABLED=true`; initial delay 120 seconds; interval 600 seconds; batch size 100 | Stops eligible idle assistants to reclaim runtime resources |

The corresponding interval/batch variables are named `DELEGATION_RULES_WORKER_INTERVAL_SECONDS`, `DELEGATION_RULE_LOCK_LEASE_SECONDS`, `AGENT_TASK_RECONCILE_WORKER_INITIAL_DELAY_SECONDS`, `AGENT_TASK_RECONCILE_WORKER_INTERVAL_SECONDS`, `AGENT_TASK_RECONCILE_WORKER_BATCH_SIZE`, `IDLE_AGENT_STOP_WORKER_INITIAL_DELAY_SECONDS`, `IDLE_AGENT_STOP_WORKER_INTERVAL_SECONDS`, and `IDLE_AGENT_STOP_WORKER_BATCH_SIZE`.

`AGENT_IDLE_STOP_AFTER_SECONDS` defaults to 3600, one hour. An idle assistant is scaled to zero; a message sent to it starts it again (the chat says so and sends the message once the runtime is ready), and the Start action does the same. A stopped assistant after a quiet hour is therefore expected behavior rather than a crash. The audit action is `auto_stop_agent`; its details say `runtime_confirmed: true` when the runtime itself reported nothing in flight.

Idle is checked from both sides, because neither sees everything. The Portal knows the traffic to an assistant (`agents.last_activity_at`, set by the proxy on any use) and the tasks it dispatched. The runtime knows its work: before a stop the worker asks `GET /api/runtime/activity` and leaves the assistant alone while a chat run or a task is in flight, however long ago the member closed the browser; once the work has ended, the hour counts from that moment. These assistants are never stopped for being idle:

- one with an active Portal task;
- one that an enabled delegation rule dispatches to: a rule fires when its source changes, and a dispatch does not start a stopped assistant.

A runtime that cannot answer the question (an image from before it existed, which answers 404, or a pod that does not respond within 5 seconds) may be in the middle of something the Portal cannot see. Such an assistant is stopped only after `AGENT_IDLE_STOP_UNVERIFIED_AFTER_SECONDS` without traffic (default 259200, three days, the threshold every assistant had before), and its runtime is asked again an hour later. Right after an upgrade every running assistant is in this group until it restarts on the new runtime image. One pass asks at most `IDLE_AGENT_STOP_WORKER_BATCH_SIZE` runtimes, the assistants idle for longest first. `AGENT_IDLE_STOP_AFTER_SECONDS=0` switches idle stops off.

What a stop costs is one cold start for whoever comes back: the pod is scheduled, the runtime boots and the readiness probe (every 3 seconds) reports it. Nothing stored is lost; a turn waiting on a question card is picked up again. A process an assistant left running in its pod (a dev server it started for a preview) ends with the pod.

Runtime task polling defaults to a 3600-second timeout and a one-second interval (`AGENT_TASK_RUNTIME_POLL_TIMEOUT_SECONDS`, `AGENT_TASK_RUNTIME_POLL_INTERVAL_SECONDS`). Reconciliation also uses bounded status-response size and missing/unreachable grace periods; consult [config.py](../app/config.py) before changing `AGENT_TASK_RUNTIME_STATUS_MAX_BYTES`, `AGENT_TASK_RUNTIME_MISSING_STALE_AFTER_SECONDS`, or `AGENT_TASK_RUNTIME_UNREACHABLE_STALE_AFTER_SECONDS`.

### Logs and request tracing

For local development, read the Uvicorn terminal. Add `DEBUG=true` to `.env` and restart for application debug logging when needed; `--log-level debug` controls Uvicorn logging. For Docker use `docker logs`; for Kubernetes:

```text
kubectl logs -n default deployment/efp-portal-deployment -c portal-container --tail=200
kubectl get pods -n efp-agents
kubectl get events -n efp-agents --sort-by=.lastTimestamp
```

Use a real pod name returned by the second command for `kubectl describe pod` and `kubectl logs`. An init-container failure needs the init container's logs; a runtime error needs `-c agent`.

Portal HTTP responses include `X-Trace-Id`. Request logs include the method, path, status, duration, and trace ID; runtime work can also include task, dispatch, and agent identifiers. Record these IDs and the approximate time when reporting a problem. HTTP middleware duration measures time until response headers; a streaming chat continues after that. Use streaming/proxy timing and runtime logs to investigate a slow completion.

Logs include redaction, but review exported diagnostic files before sharing them. Send the failing operation, status code, revision, and trace ID rather than a full `.env`, Secret, or connector settings.

### Errors panel

**Administration > Errors** is the first place to look when a member reports a failure. The Portal records, in `error_events`: runs that ended `failed` or `stale` (with the runtime's error code and message), assistants whose runtime failed to create, update, start, stop, restart, delete or report its status, connector **Test** probes that failed (which member, which connector), responses of 500 or more and unhandled exceptions (method, path, traceback), and every WARNING or ERROR from the Portal's own loggers (`app.*`, with the traceback when there is one). Each row carries the member, assistant, model, session, execution, task, request path and trace id that were known, so a row can be matched to the stdout log line (`trace=`) and to the assistant's pod. Messages pass through the same redaction as the logs; repeats of a Portal, log, assistant or connector event within five minutes for the same member, assistant and path count up instead of adding rows.

The panel groups the period's rows by problem (source, code and message with ids and numbers blanked) and lists the most recent ones; open a row for the detail and **Copy details** for a ticket. `GET /api/admin/errors?days=7&source=execution&q=timeout` returns the same data, `GET /api/admin/errors/{id}` one event, and `GET /api/admin/errors/export.csv?days=7` the period as CSV. `ERROR_LOG_RETENTION_DAYS` (90) and `ERROR_LOG_MAX_ROWS` (50000) bound the table, `ERROR_LOG_CAPTURE_LEVEL` (`WARNING`) sets the lowest log level recorded, and `ERROR_LOG_ENABLED=false` turns the collection off.

### What to monitor

Track Portal availability and response failures, database storage, persistent-volume capacity, pending/crashing runtime pods, task failures, delegation execution history, and provider/connector reachability. The current app exposes `/health` and `/actuator/health`; this guide does not assume a built-in Prometheus metrics endpoint. Arrange log collection and cluster monitoring through your deployment platform.

## 13. Back up, upgrade, and recover

### What belongs in a backup

Keep a coordinated, access-controlled backup of:

1. The Portal database, including the Alembic revision and all metadata.
2. The runtime shared volume, including workspace and runtime state directories.
3. Deployment configuration, image identifiers, repository revisions, and any custom manifests.
4. Required Secrets and encryption keys through your approved secret-backup process.

Database contents include connection information and credentials. A code clone is not a database backup; a database backup is not a backup of runtime workspace files. Keep `SECRET_KEY` and `EFP_CONFIG_KEY` records with the correct installation and protect them appropriately.

### A simple local SQLite backup

For a beginner's local installation, stop Portal first with **Ctrl+C**. Ensure no second process is using the same database. The following Python command uses SQLite's backup API and verifies the resulting file; it creates `portal-before-upgrade.db` in the current directory. Use a fresh backup filename each time and store it securely outside the Git checkout afterward.

Windows:

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; source=sqlite3.connect('file:portal.db?mode=ro', uri=True); target=sqlite3.connect('portal-before-upgrade.db'); source.backup(target); print(target.execute('PRAGMA integrity_check').fetchone()[0]); target.close(); source.close()"
```

macOS or Linux:

```bash
.venv/bin/python -c "import sqlite3; source=sqlite3.connect('file:portal.db?mode=ro', uri=True); target=sqlite3.connect('portal-before-upgrade.db'); source.backup(target); print(target.execute('PRAGMA integrity_check').fetchone()[0]); target.close(); source.close()"
```

Expected output is `ok`. These commands assume the section 4 database path; substitute the actual file for another installation. The backup filename is not ignored by the existing `.gitignore`, so do not commit it.

For Docker or Kubernetes, arrange a consistent backup of the mounted database and runtime volumes with their storage owner. Do not blindly copy a live SQLite file while workers are writing to it. Quiesce Portal and runtime work for a coordinated recovery point, or use a database-aware backup/snapshot procedure and verify restoration.

### Upgrade sequence

1. Record the current Git revision, image tags/digests, database revision, and configuration. Review incoming migrations and runtime compatibility changes.
2. Test the upgrade with a copy of the database and a suitable test runtime environment. Disable outbound/scheduled work in a restored test environment until its effects are controlled.
3. Arrange a maintenance window. Finish or stop active work and pause scheduled delegations as appropriate.
4. Stop the old Portal process and create the coordinated backup described above.
5. Update to the intended source/image. Keep code, migration files, and installed dependencies aligned.
6. For local Python, install updated requirements, run `alembic upgrade head`, then start Portal. For the current Docker/Kubernetes image, the entrypoint migrates automatically **before** it starts serving.
7. Verify the database revision, Portal health, login, member access, one real assistant, chat/session continuity, files, and a controlled task. Re-enable scheduled work after these checks.

Startup also seeds access entries, creates a connector-settings row for any member without one (binding their unbound assistants to it), normalizes persisted connector-settings data, and classifies rows from before connector modes existed (migration `20261007_0039`): a connector whose stored values equal the current Default connectors follows them from then on, one whose values differ stays the member's own; nothing an assistant sees changes. When upgrading across migration `20260925_0036`, read [Upgrading from multiple profiles](#upgrading-from-multiple-profiles) first. The recovery point must precede the first startup of the upgraded application, not merely precede the manual migration command.

Migration `20261130_0051` drops the columns that recorded a runtime choice (`agents.runtime_type` with its index, and `assistant_types.runtime_type`). An assistant recorded there on the retired second runtime is given the deployment's default image (`DEFAULT_AGENT_IMAGE_REPO` / `DEFAULT_AGENT_IMAGE_TAG`, as set when the migration runs); its pod keeps the old image until the assistant is next started or restarted, and its earlier sessions are not carried over. `agent_executions`, `error_events` and `usage_daily_rollups` keep an unused `runtime_type` column.

### Recovery and rollback

If the new version fails, stop it before attempting recovery. Retain its logs and the failed database for diagnosis. Restore the previously verified database and compatible runtime storage/configuration using your recovery procedure, then start the matching previous code/image. Test this process before relying on it during an incident.

Starting an old image against a newly migrated database is not a complete rollback. Schema downgrades may discard data and do not reverse all application-level changes; do not use `alembic downgrade` as a generic undo button. Likewise, `kubectl rollout undo` changes Deployment configuration but does not restore the database or shared files. With a source-clone Deployment that tracks a moving `master`, a pod restart may fetch newer source even if the Deployment template is unchanged.

## 14. Explore the API

After starting Portal, open [Swagger UI](http://127.0.0.1:8000/docs), [ReDoc](http://127.0.0.1:8000/redoc), or [OpenAPI JSON](http://127.0.0.1:8000/openapi.json). Substitute your deployment origin or alternate port. The current running application's schema is the best reference for required request fields, response models, and operation names.

Sign in in the same browser and origin before trying authenticated operations. Authentication uses the Portal session cookie; there is no general API-key or bearer-token flow documented here. The read-only `GET /api/auth/me` and `GET /api/agents/defaults` operations are good first checks. Swagger's **Try it out** performs real requests, so use a development installation before experimenting with create, delete, dispatch, or run-once operations.

| API group | Representative current paths | What it covers |
| --- | --- | --- |
| Authentication | `/api/auth/login`, `/logout`, `/me`, `/me/onboarding-complete`, `/copilot/start`, `/copilot/check` under `/api/auth` | Password/session login, first-run state, external Copilot login |
| Members | `/api/users`, `/api/users/admin-overview`, `/api/users/allowlist`, `/api/users/allowlist/bulk`, `/api/users/move-to-group`, `/api/users/{user_id}` | Administrator-managed accounts, membership, roles, and usage overview |
| Assistants | `/api/agents/defaults`, `/mine`, `/public`, `/status`, `/simple`, `/{agent_id}` under `/api/agents` | Defaults, lists, creation, editing, lifecycle, sharing, status, and deletion |
| Assistant types | `/api/assistant-types`, `/api/assistant-types/{type_id}` | List and administrator-maintained creation presets |
| Connector settings | `GET /api/runtime-profile`, `PATCH /api/runtime-profile` | The caller's own settings row as one document: `id`, `owner_user_id`, `config_json` (secrets redacted), `revision`, timestamps. `PATCH` takes `{config_json}` and applies the same Secret update and idle-restart policy as a connector save. Replaces the former `/api/runtime-profiles*` routes |
| Administrator settings | `/api/admin/agents`, `/api/admin/audit-logs`, `/api/admin/runtime-profile-seed` | All-assistant listing, audit records, Default connectors seed |
| Groups | `/api/groups`, `/api/groups/{id}`, `/api/groups/{id}/defaults` | Groups (system administrators create, rename, delete with `move_to`), a group's Default connectors (its administrators) |
| Git repository lookup | `/api/git-repos/branches` | Branch discovery for repository-backed setup |
| Connectors | `/api/connectors`, `/api/connectors/{connector_type}`, `/{connector_type}/verify` | Every connector's state for the member; configuration and verification of local connectors (service connectors are read-only here) |
| Copilot authorization | `/api/copilot/auth/start`, `/api/copilot/auth/check` | Authorize the Model provider connector for an authenticated member |
| Tasks | `/api/agent-tasks`, `/api/agent-tasks/async`, `/api/my/tasks`, `/api/agents/{agent_id}/tasks` | Create, list, dispatch, follow up, rerun, cancel, and inspect tasks |
| Delegations | `/api/delegation-rules`, `/source-preview`, `/schedule-preview`, `/{rule_id}/run-once`, `/{rule_id}/runs`, `/{rule_id}/events` under `/api/delegation-rules` | Rule configuration, previews, execution history, and manual trigger |
| Runtime capability catalog | `/api/runtime-capability-catalog/sync`, `/latest` | Synchronize and inspect runtime capability snapshots |
| Runtime proxy | `/a/{agent_id}/{subpath}` | Forward runtime HTTP operations after Portal access checks |
| Internal session metadata | `/api/internal/agents/{agent_id}/sessions/metadata`, `/api/internal/agents/{agent_id}/sessions/{session_id}/metadata` | Runtime callbacks and agent-scoped session metadata |

The UI also uses `/app/...` HTML/form endpoints for panels, connector saves and tests (`/app/connectors/{type}/panel`, `/save`, `/test/{target}`), and chat submission. The runtime proxy is generic: OpenAPI does not expand every runtime-owned route, and WebSocket event streams are not regular Swagger operations. Consult the runtime repository/contract for those details.

The `/api/internal/...` session metadata handlers rely on the deployment's trusted-network boundary rather than the normal Portal member dependency. Keep these callback routes inside the intended trusted network; do not assume the word `internal` automatically makes a public ingress reject them. The registry identifies a session by **both** `agent_id` and `session_id`.

## 15. Develop and test changes

Create a development branch from the intended revision and use a separate database from production. The repository's main components are:

| Path | Purpose |
| --- | --- |
| `app/main.py` | Application wiring, startup/schema checks, workers, health, and static assets |
| `app/config.py` | Settings and defaults |
| `app/web.py`, `app/templates/` | Browser pages, panels, and form handlers |
| `app/api/` | JSON APIs and runtime proxy routes |
| `app/schemas/` | Request/response validation |
| `app/models/`, `app/repositories/` | Database models and data access |
| `app/services/` | Provisioning, connectors, authentication, tasks, and workers |
| `app/static/js/`, `app/static/css/` | Browser behavior and styles |
| `app/static/lib/` | Vendored frontend libraries |
| `alembic/versions/` | Ordered database schema migrations |
| `tests/`, `integration/` | Portal tests and the selected contract smoke suite |

The normal UI does not need an npm build step. Node.js is used by the JavaScript syntax checks and relevant tests. Install the Python test dependency, then run the checks corresponding to CI.

Windows:

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
$env:PYTHONPATH = "."
$env:K8S_ENABLED = "false"
node --check app/static/js/chat_ui.js
node --check app/static/js/composer_skill_chip.js
.\.venv\Scripts\python.exe -m pytest tests/
```

macOS or Linux:

```bash
.venv/bin/python -m pip install pytest
export PYTHONPATH=.
export K8S_ENABLED=false
node --check app/static/js/chat_ui.js
node --check app/static/js/composer_skill_chip.js
.venv/bin/python -m pytest tests/
```

The [Portal smoke suite](../integration/README.md) runs a selected group of contract tests without real runtime services:

```bash
PATH="$PWD/.venv/bin:$PATH" bash integration/scripts/smoke_portal.sh
```

On Windows use an appropriate Bash environment with its own correctly installed Python environment, or run the selected test files with the Windows virtual environment. A Windows virtual environment's binaries are not a Linux virtual environment for WSL.

CI uses Python 3.11, Node.js 20, the complete `tests/` suite, the two JavaScript syntax checks above, and a Docker image build. Tests that mock cluster/runtime services validate Portal behavior; they do not prove live cluster provisioning or successful model inference.

When changing database models, create and review the corresponding Alembic migration, test a fresh database and an upgrade from an existing database, and update schema guards if needed. When changing runtime requests, validate the [Portal/runtime contract](PORTAL_RUNTIME_CONTRACT.md) and compatible runtimes. When changing the UI, check it in a browser and update screenshots/tutorial steps if member-facing behavior changes.

## 16. Troubleshoot common problems

| Symptom | Check and next action |
| --- | --- |
| `No module named ...` | Use the same virtual-environment Python for installing requirements and starting Portal. Run from the repository root. |
| `Database schema is incomplete` or missing columns | Stop Portal and run `alembic upgrade head` with the same environment and database path; compare `current` with `heads`. |
| `unable to open database file` | Verify that the parent directory exists and is writable, and that the Docker/Kubernetes data mount is present. |
| SQLite `database is locked` | Look for multiple Portal processes or migration processes using the same file, and check storage behavior. Do not delete the database to clear the error. |
| The website will not open | Read startup logs, confirm the process/container is running, then check host binding, port, Service, and ingress in that order. |
| Administrator login fails on a new installation | Check that migration completed and `BOOTSTRAP_ADMIN_PASSWORD` was actually supplied to the server process. Use `/admlogin`. |
| Changing the bootstrap password did not reset login | Startup does not overwrite an existing administrator's password. Use your established administrator recovery process and a verified backup; do not remove the database. |
| Login page only shows external sign-in | Use `/admlogin`, or disable both external methods for the local exercise. Copilot login is enabled by default. |
| SSO redirects to an example company domain | Replace/clear the example `SSO_ISSUER_URL` and related enterprise settings in the active Deployment. |
| SSO callback fails | Check the exact `<BASE_URI>/auth` registration, client settings, Portal-to-IdP connectivity, proxy choice, and CA trust. |
| Member is not on the allowlist | Compare the returned SSO/GitHub username with the allowlist entry, including suffix normalization. An administrator must grant the matching name access. |
| Revoked access returns after a restart | Remove that name from `PORTAL_USER_ALLOWLIST` deployment configuration as well as the UI. |
| Assistant says Running but chat fails locally | Check whether Kubernetes is disabled or failed to initialize. The no-op mode does not create a runtime. |
| No assistant pod appears despite `K8S_ENABLED=true` | Confirm in-cluster credentials or kubeconfig loading and RoleBinding. Kubernetes initialization can fall back to disabled mode. |
| Pod is Pending | Inspect events for unbound PVCs, insufficient resource requests, scheduling rules, and volume attachment/access-mode constraints. |
| `ImagePullBackOff` | Check the runtime image/tag, registry connectivity, and registry authorization on cluster nodes. |
| Init container fails to clone | Inspect that init container's logs; check repository URL, branch, subdirectory, outbound access, and the token in the correct namespace. |
| Private repository branch list is empty/fails | Check Portal's `GIT_REPO_AUTH_PAT`, Git availability in the Portal image, network access, repository permissions, and branch lookup timeout. |
| `CreateContainerConfigError` | Check whether the referenced `efp-profile-*` Secret exists and contains `config.json` and `revision`. A profile Secret is intentionally mandatory for startup. |
| Runtime never becomes Ready or reports `ENC:` decryption failure | Compare the Portal's effective `EFP_CONFIG_KEY` with the runtime Secret key and verify compatible runtime decryption support. Check runtime logs without publishing secret values. |
| Saved connector does not seem active | Check the save message for busy or failed restarts, whether the assistant shows **Restart to apply**, runtime readiness, and the applied revision. Running pods do not reread changed environment variables automatically. |
| AI Platform connection fails | Check centrally managed hosts/paths and member credentials/usercase. Test from the correct network location. |
| Runtime proxy cannot resolve `svc.cluster.local` | Portal outside the cluster may lack cluster DNS/routing. Use a supported reachable service arrangement; for NodePort export the reachable Kubernetes node IP in the Portal process environment, not just `.env`. |
| Chat disconnects during long work | Check ingress/proxy timeouts and streaming/WebSocket support, then runtime logs. A responsive health endpoint does not prove a stream stayed open. |
| Upload returns HTTP 413 | Align `EFP_MAX_UPLOAD_MB`, the runtime's limit, and all proxy body-size limits. |
| Chat upload returns HTTP 415 or reports an unsupported type | Check the filename extension against `EFP_CHAT_UPLOAD_EXTENSIONS`, then verify the runtime parser supports that format. Images are stored and read through the Image analysis connector or Productivity Suite; the chat model receives them only with `EFP_CHAT_VISION` on. |
| Upload says the runtime does not expose the chat attachment API | Deploy a compatible current runtime image and restart the assistant. |
| Attachment uploads but says text not extracted | Inspect the extraction error, confirm runtime parser support, and try a readable UTF-8 text export to isolate format-specific failures. |
| Local bridge package returns 404 | Supply the bridge archive or configure the correct platform download URL. The Portal source does not include all built packages. |
| Connector saves but cannot verify/run | Check the local bridge process/port and version (protocol 2), that it is connected to this browser (the panel shows **Connect** otherwise), the allowed Portal origin, Chromium local-network permission, what is switched on in the bridge settings on that computer, the EFP Chrome window, and the originating Portal tab. The browser performs the local connection test. |
| Delegation does not run | Check rule enabled state, source credentials, schedule/timezone preview, worker enabled state, and rule run/event history. |
| Task stays active after runtime failure | Check reconciliation worker status and the configured missing/unreachable grace periods before manually altering anything. |
| Assistant stopped after several idle days | Check for the `auto_stop_agent` audit action and restart the assistant through Portal. |
| `OOMKilled` or repeated runtime restarts | Open the assistant's details: Resources shows its limit, live usage, restart count and the reason for the last restart. Then adjust resource settings with cluster capacity in mind (see "Reading an assistant's resources"). |
| UI looks old after deployment | Confirm the running revision and static-file mounts; refresh the browser and check caching proxies. Application code and static assets must belong to the same release. |

For an unresolved issue, collect the Git/image revision, operation, approximate time, affected assistant/task IDs, HTTP status and trace ID, Portal log excerpt, and relevant pod event/runtime log excerpt. Include what you expected and what happened. Keep credentials and private user content out of the report.

## 17. Reference documents and source files

- [Beginner Guide](BEGINNER_GUIDE.md): illustrated member and administrator workflows.
- [Repository README](../README.md): overview and configuration entry point.
- [Kubernetes deployment](../k8s/README.md): manifest-specific installation steps.
- [Kubernetes troubleshooting](K8S_TROUBLESHOOTING.md): cluster diagnosis and runtime provisioning details.
- [Portal/runtime contract](PORTAL_RUNTIME_CONTRACT.md): request trust, ownership, metadata, and runtime compatibility.
- [Connector contract](CONNECTORS_CONTRACT.md): browser connector behavior and configuration contract.
- [Productization notes](PHASE5_PRODUCTIZATION.md): migration and capability-snapshot details.
- [Integration smoke suite](../integration/README.md): scope and execution of selected Portal tests.
- [Local bridge downloads](../app/static/downloads/README.md): package distribution requirements.
- [Configuration source](../app/config.py), [Dockerfile](../Dockerfile), and [CI workflow](../.github/workflows/ci.yml): exact defaults and startup/check commands for this revision.

When a newer revision changes an endpoint, setting, or screen, compare the running OpenAPI schema and checked-out source with this guide before applying older instructions.
