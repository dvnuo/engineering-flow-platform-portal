from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field
from typing import Optional


class Settings(BaseSettings):
    app_name: str = "Engineering Flow Platform Portal"
    base_uri: str = ""
    debug: bool = False
    database_url: str = "sqlite:///./portal.db"
    secret_key: str = "change-me-in-production"
    # Outside debug mode the Portal refuses to start with the default key above
    # (app/security/startup_checks.py). True keeps an installation that never
    # set SECRET_KEY running, with a warning at every start, until it has one.
    allow_insecure_secret_key: bool = Field(default=False, validation_alias="ALLOW_INSECURE_SECRET_KEY")
    session_cookie_name: str = "portal_session"
    # State-changing requests that carry the session cookie must come from the
    # Portal's own pages, and the events WebSocket checks its Origin the same
    # way (app/security/origin_guard.py). False switches both checks off.
    origin_guard_enabled: bool = Field(default=True, validation_alias="ORIGIN_GUARD_ENABLED")
    portal_internal_base_url: str = Field(default="", validation_alias="PORTAL_INTERNAL_BASE_URL")
    # The cluster-only APIs runtimes call at PORTAL_INTERNAL_BASE_URL
    # (app/security/internal_api.py). AUTH_REQUIRED: /api/internal/* rejects a
    # call without the assistant's trust token; false still serves it (a wrong
    # token is rejected either way) while assistants are restarted onto runtime
    # images that send one. BLOCK_FORWARDED: /api/internal/ and /api/app-host/
    # answer 404 to a request that came through a reverse proxy.
    internal_api_auth_required: bool = Field(default=False, validation_alias="INTERNAL_API_AUTH_REQUIRED")
    internal_api_block_forwarded: bool = Field(default=True, validation_alias="INTERNAL_API_BLOCK_FORWARDED")
    # Preferred runtime-catalog alignment hook for Portal runtime compatibility metadata.
    # If this snapshot is missing/invalid, Portal falls back to deterministic local seed mappings.
    runtime_capability_catalog_snapshot_json: str = Field(
        default="",
        validation_alias="RUNTIME_CAPABILITY_CATALOG_SNAPSHOT_JSON",
    )

    # AI Platform connection details are deployment-managed. Runtime Profile
    # users only provide username/password/usercase; these fixed values are
    # materialized into the runtime config immediately before test/sync/use.
    ai_platform_chat_host: str = Field(default="", validation_alias="AI_PLATFORM_CHAT_HOST")
    ai_platform_chat_uri: str = Field(
        default="/v1/api/v1/chat/completions",
        validation_alias="AI_PLATFORM_CHAT_URI",
    )
    # Optional native Responses API path on the same chat host. A ``{usercase}``
    # placeholder is filled from the profile's auth.usercase at projection time;
    # empty keeps the runtime on chat/completions.
    ai_platform_responses_uri: str = Field(default="", validation_alias="AI_PLATFORM_RESPONSES_URI")
    ai_platform_ib2b_host: str = Field(default="", validation_alias="AI_PLATFORM_IB2B_HOST")
    ai_platform_ib2b_uri: str = Field(default="", validation_alias="AI_PLATFORM_IB2B_URI")
    ai_platform_trust_token_header: str = Field(
        default="X-XXXX-E2E-Trust-Token",
        validation_alias="AI_PLATFORM_TRUST_TOKEN_HEADER",
    )
    ai_platform_tracking_prefix: str = Field(default="EFP", validation_alias="AI_PLATFORM_TRACKING_PREFIX")

    # HEET, the engineering metrics service, is one service at one address,
    # so the address is the deployment's and a member's HEET connector holds
    # a token only. The Portal reads it for the connector's Test button and
    # for apps that call HEET; assistants do not, the heet CLI carries the
    # address itself. The part before paths such as /people/v2.
    heet_base_url: str = Field(default="", validation_alias="HEET_BASE_URL")

    bootstrap_admin_username: str = Field(default="admin", validation_alias="BOOTSTRAP_ADMIN_USERNAME")
    bootstrap_admin_password: str = Field(default="", validation_alias="BOOTSTRAP_ADMIN_PASSWORD")
    portal_user_allowlist: str = Field(
        default="",
        validation_alias=AliasChoices("PORTAL_USER_ALLOWLIST", "REGISTRATION_ALLOWLIST"),
    )
    # Shown on the "not on the allowlist" page so a blocked user knows who can
    # grant access instead of only being told to refresh. Free-form: a name, a
    # team channel, or a mailto:/https: link.
    portal_support_contact: str = Field(default="", validation_alias="PORTAL_SUPPORT_CONTACT")

    # Single sign-on (OpenID Connect authorization-code flow, e.g. Keycloak).
    # SSO is enabled only when SSO_ISSUER_URL is set; otherwise /login serves
    # the username/password form. The issuer is the realm base, for Keycloak
    # "https://<host>/realms/<realm>"; the authorize and token endpoints are
    # derived from it. BASE_URI must be the portal's public origin so the
    # callback (BASE_URI + /auth) matches the redirect URI registered at the IdP.
    sso_issuer_url: str = Field(default="", validation_alias="SSO_ISSUER_URL")
    # The browser is redirected to SSO_ISSUER_URL; the server-side token
    # exchange calls SSO_INTERNAL_ISSUER_URL, for deployments where the portal
    # reaches the IdP through a different host (cluster-internal service,
    # proxy) than the user's browser does. Empty means "same as SSO_ISSUER_URL".
    sso_internal_issuer_url: str = Field(default="", validation_alias="SSO_INTERNAL_ISSUER_URL")
    sso_client_id: str = Field(default="webapp", validation_alias="SSO_CLIENT_ID")
    sso_client_secret: str = Field(default="", validation_alias="SSO_CLIENT_SECRET")
    sso_scope: str = Field(default="read write", validation_alias="SSO_SCOPE")
    sso_verify_tls: bool = Field(default=True, validation_alias="SSO_VERIFY_TLS")
    # Extra CA certificates (a PEM file or a directory of them) the connector
    # Test probes trust on top of the container's system store and certifi;
    # see app/services/tls_trust.py. For an internal CA or a TLS-inspecting
    # egress proxy that the runtime images already trust.
    portal_ca_bundle: str = Field(default="", validation_alias="PORTAL_CA_BUNDLE")
    # Outbound proxy settings for the portal's own HTTP calls (see
    # app/services/outbound_http.py): empty = honour HTTP(S)_PROXY / NO_PROXY
    # from the pod environment, "direct" = ignore them, or an explicit proxy
    # URL. github.com (Copilot device flow + user lookup) usually needs the
    # egress proxy inside the cluster; the IdP usually must not use it.
    sso_proxy_url: str = Field(default="", validation_alias="SSO_PROXY_URL")
    github_proxy_url: str = Field(default="", validation_alias="GITHUB_PROXY_URL")
    github_http_timeout_seconds: int = Field(default=30, validation_alias="GITHUB_HTTP_TIMEOUT_SECONDS")

    # GitHub Copilot sign-in: the same GitHub device flow the runtime-profile
    # panel uses, offered on the login page. Before starting it, members are
    # sent to the enterprise SSO page below (opened in a new tab) so their
    # GitHub session is already authorized for the enterprise; leave it empty
    # to skip that step.
    copilot_login_enabled: bool = Field(default=True, validation_alias="COPILOT_LOGIN_ENABLED")
    github_enterprise_sso_url: str = Field(default="", validation_alias="GITHUB_ENTERPRISE_SSO_URL")
    # Enterprise-managed GitHub accounts carry the enterprise short code as a
    # login suffix ("12345678_emucompany"). The portal username is the part
    # before it, so it matches the employee id used on the allowlist and by
    # SSO. Empty keeps the GitHub login as is.
    github_username_suffix: str = Field(default="", validation_alias="GITHUB_USERNAME_SUFFIX")

    agents_namespace: str = "efp-agents"
    agents_volume_sub_path_prefix: str = "efp-agents"
    k8s_enabled: bool = False
    k8s_storage_class: str = "local-path"
    k8s_pvc_size: str = "20Gi"
    k8s_pvc_access_modes: list = ["ReadWriteOnce"]
    k8s_incluster: bool = True
    k8s_kubeconfig: Optional[str] = "/etc/rancher/k3s/k3s.yaml"
    k8s_agent_service_type: str = "ClusterIP"
    # GitHub HTTPS clone uses token-only auth. Username is fixed to x-access-token in askpass.
    k8s_git_token_key: Optional[str] = "GIT_TOKEN"
    git_repo_auth_username: str = Field(
        default="x-access-token",
        validation_alias=AliasChoices("GIT_REPO_AUTH_USERNAME", "GIT_USERNAME"),
    )
    git_repo_auth_pat: str = Field(
        default="",
        validation_alias=AliasChoices("GIT_REPO_AUTH_PAT", "GIT_PAT", "GIT_TOKEN"),
    )
    git_repo_ls_remote_timeout_seconds: int = Field(
        default=12,
        validation_alias="GIT_REPO_LS_REMOTE_TIMEOUT_SECONDS",
    )

    # Default agent config (image repo without tag)
    default_agent_image_repo: str = "ghcr.io/dvnuo/engineering-flow-platform"
    default_agent_image_tag: str = "latest"
    default_agent_git_image: str = "alpine/git:latest"
    default_agent_settings_repo_url: str = Field(
        default="https://github.com/dvnuo/engineering-flow-platform-agents",
        validation_alias="DEFAULT_AGENT_SETTINGS_REPO_URL",
    )
    default_agent_settings_branch: str = Field(
        default="master",
        validation_alias="DEFAULT_AGENT_SETTINGS_BRANCH",
    )
    default_agent_settings_repo_subdir: str = Field(
        default="",
        validation_alias="DEFAULT_AGENT_SETTINGS_REPO_SUBDIR",
    )
    default_agent_settings_asset_version: str = Field(
        default="",
        validation_alias="DEFAULT_AGENT_SETTINGS_ASSET_VERSION",
    )
    default_skill_repo_url: str = Field(
        default="https://github.com/dvnuo/engineering-flow-platform-skills",
        validation_alias="DEFAULT_SKILL_REPO_URL",
    )
    default_skill_branch: str = Field(
        default="master",
        validation_alias="DEFAULT_SKILL_BRANCH",
    )
    default_skill_repo_subdir: str = Field(
        default="",
        validation_alias="DEFAULT_SKILL_REPO_SUBDIR",
    )
    default_skill_asset_version: str = Field(
        default="",
        validation_alias="DEFAULT_SKILL_ASSET_VERSION",
    )
    default_agent_disk_size_gi: int = 20
    # Resource requests for a new agent pod. Kubernetes quantities; an empty
    # value leaves that request unset (the pod then only carries the limits
    # below). Configurable via DEFAULT_AGENT_CPU / DEFAULT_AGENT_MEMORY.
    #
    # The request is what the scheduler sets aside whether or not the assistant
    # is doing anything, so it is sized for an assistant that waits: a waiting
    # runtime uses almost no CPU, and CPU can be shared, so the CPU request is
    # small and the limit below lets a build or a test run use what the node
    # has free. Memory cannot be taken back from a pod that holds it, so the
    # memory request stays at what a working runtime holds.
    default_agent_cpu: str = Field(default="100m", validation_alias="DEFAULT_AGENT_CPU")
    default_agent_memory: str = Field(default="512Mi", validation_alias="DEFAULT_AGENT_MEMORY")
    # Hard ceilings on agent pod resources. Without limits, a runaway pod can
    # consume a whole node's CPU and hoard memory (never OOMKilled). Set as
    # Kubernetes quantities; empty string disables that limit. Above its CPU
    # request a pod only gets CPU nobody else is asking for: when several are
    # busy at once, each gets a share in proportion to its request.
    default_agent_cpu_limit: str = Field(default="2", validation_alias="DEFAULT_AGENT_CPU_LIMIT")
    default_agent_memory_limit: str = Field(default="2Gi", validation_alias="DEFAULT_AGENT_MEMORY_LIMIT")
    # Local (node) disk an agent pod may use outside its workspace volume: the
    # container's writable layer, /tmp and logs. Unset by default, which leaves
    # the pod template exactly as it was. With a limit set, a pod that writes
    # more than that is evicted with a reason that says so, instead of filling
    # the node's disk and having the node evict whichever pods it picks. The
    # workspace itself is a separate volume and is not counted. Kubernetes
    # quantities (for example "2Gi" and "10Gi"); empty leaves each one unset.
    default_agent_ephemeral_storage: str = Field(default="", validation_alias="DEFAULT_AGENT_EPHEMERAL_STORAGE")
    default_agent_ephemeral_storage_limit: str = Field(
        default="",
        validation_alias="DEFAULT_AGENT_EPHEMERAL_STORAGE_LIMIT",
    )
    default_agent_mount_path: str = "/workspace"
    # Overrides for the runtime's shell tool, handed to every agent pod under
    # the same names and only when set (empty keeps the runtime's defaults and
    # leaves the pod template unchanged). The runtime stops a command that is
    # about to push the assistant past its memory limit once this share of the
    # limit is in use (its default is 90; 0 switches that off), and holds this
    # many bytes of each of a command's output streams (its default is 8 MiB).
    shell_memory_guard_percent: str = Field(default="", validation_alias="EFP_SHELL_MEMORY_GUARD_PERCENT")
    shell_capture_max_bytes: str = Field(default="", validation_alias="EFP_SHELL_CAPTURE_MAX_BYTES")

    # User-facing maximum upload size (MB) for chat attachments and workspace
    # files. Must be matched by the runtime aiohttp client_max_size (same env)
    # and the ingress proxy-body-size annotation, or the smallest of the three
    # wins.
    max_upload_mb: int = Field(default=25, validation_alias="EFP_MAX_UPLOAD_MB")
    # Chat composer attachment allowlist: comma-separated file extensions
    # (case-insensitive, leading dots optional) the chatbox accepts for
    # "attach a file and ask the model about it". It drives the composer's
    # file picker and client-side check, is enforced by the upload proxy, and
    # is handed to every agent pod as EFP_CHAT_UPLOAD_EXTENSIONS together with
    # EFP_MAX_UPLOAD_MB so the runtime accepts the same set. The default is
    # what Productivity Suite accepts plus the text formats: pdf/docx/xlsx/
    # pptx/csv go through their parsers, a zip is projected as its listing
    # plus the text files inside, any UTF-8 text format (txt, md, log, json,
    # yaml, xml, source files, ...) is projected as text, and images plus the
    # office formats the runtime cannot parse (doc, dot, xls) are forwarded:
    # stored and listed to the assistant. It reads an image through the
    # Image analysis connector (inspect-image on AI Platform) and, where that
    # is not set up or fails, through Productivity Suite in the member's
    # browser, which is also the only route for doc, dot and xls (the chat
    # model cannot see images; EFP_CHAT_VISION below). A deployment with
    # neither trims the list. See app/utils/chat_upload_policy.py.
    chat_upload_extensions: str = Field(
        default="pdf,docx,xlsx,csv,txt,log,pptx,zip,md,yaml,yml,json,xml,doc,dot,xls,png,jpg,jpeg,jpe,jfif,tiff,webp,bmp",
        validation_alias="EFP_CHAT_UPLOAD_EXTENSIONS",
    )
    # Whether the chat model is sent images. Off (the default), no chat
    # provider gets image parts, GitHub Copilot and AI Platform alike: an
    # attached image goes the way described above. On, every agent pod gets
    # EFP_CHAT_VISION=1 and its runtime inlines images into the chat request
    # as it used to, whatever the provider. An operator's switch for a
    # deployment whose chat models do accept images; members have no control
    # for it. The runtimes read the older EFP_COPILOT_VISION_VIA_CHAT as the
    # same switch.
    chat_vision: bool = Field(default=False, validation_alias="EFP_CHAT_VISION")
    # Directory holding the Appium Inspector web build (the dist-browser
    # folder of the appium-inspector-plugin npm package). Empty disables the
    # hosted Inspector; members then use the desktop app. The Inspector talks
    # to the local bridge on the member's computer, never to Portal.
    appium_inspector_dir: str = Field(default="", validation_alias="EFP_APPIUM_INSPECTOR_DIR")
    # Directory of the Windows tools the desktop app downloads: <tool>.exe, or
    # <tool>.zip for a tool that is a folder (app/services/desktop/catalogue.py).
    # Empty, or a directory with no tool in it, turns the Portal's desktop side
    # off: its pages and its API answer 404. The image sets it to the directory
    # scripts/prepare-desktop-tools.sh fills before the build.
    desktop_tools_dir: str = Field(default="", validation_alias="EFP_DESKTOP_TOOLS_DIR")
    # The oldest desktop app this Portal still answers, such as 0.5.0; empty
    # answers any. An older app is told to update (app/services/desktop/release.py).
    desktop_minimum_version: str = Field(default="", validation_alias="EFP_DESKTOP_MINIMUM_VERSION")
    # Releases of the desktop app and of its tools, which an administrator
    # pulls from GitHub on /desktop/releases (app/services/desktop/pull.py):
    # a new build then reaches the members without a new Portal image. The
    # repositories are named as owner/name on the GitHub at
    # APPS_GITHUB_API_URL. The token reads their releases; empty uses
    # GIT_REPO_AUTH_PAT. The directory is where a pulled release is kept: on a
    # volume, so that it outlasts the pod. A pulled file is offered instead of
    # the one of the same name in EFP_DESKTOP_TOOLS_DIR.
    desktop_app_repo: str = Field(default="dvnuo/engineering-flow-platform-desktop", validation_alias="EFP_DESKTOP_APP_REPO")
    desktop_tools_repo: str = Field(default="dvnuo/engineering-flow-platform-tools", validation_alias="EFP_DESKTOP_TOOLS_REPO")
    desktop_github_token: str = Field(default="", validation_alias="EFP_DESKTOP_GITHUB_TOKEN")
    desktop_releases_dir: str = Field(default="data/desktop-releases", validation_alias="EFP_DESKTOP_RELEASES_DIR")
    # The network recordings use when a member's BrowserStack connector does
    # not say: "" (public), "private-managed" (start BrowserStack Local on
    # the member's computer), or "private-external". Teams whose apps live on
    # the private network set private-managed once here.
    mobile_default_network: str = Field(default="", validation_alias="EFP_MOBILE_DEFAULT_NETWORK")

    delegation_rules_worker_enabled: bool = Field(default=True, validation_alias="DELEGATION_RULES_WORKER_ENABLED")
    delegation_rules_worker_interval_seconds: int = Field(default=15, validation_alias="DELEGATION_RULES_WORKER_INTERVAL_SECONDS")
    delegation_rule_lock_lease_seconds: int = Field(default=120, validation_alias="DELEGATION_RULE_LOCK_LEASE_SECONDS")
    agent_task_runtime_poll_timeout_seconds: int = Field(default=3600, validation_alias="AGENT_TASK_RUNTIME_POLL_TIMEOUT_SECONDS")
    agent_task_runtime_poll_interval_seconds: int = Field(default=1, validation_alias="AGENT_TASK_RUNTIME_POLL_INTERVAL_SECONDS")
    agent_task_reconcile_worker_enabled: bool = Field(default=True, validation_alias="AGENT_TASK_RECONCILE_WORKER_ENABLED")
    agent_task_reconcile_worker_initial_delay_seconds: int = Field(default=30, validation_alias="AGENT_TASK_RECONCILE_WORKER_INITIAL_DELAY_SECONDS")
    agent_task_reconcile_worker_interval_seconds: int = Field(default=5, validation_alias="AGENT_TASK_RECONCILE_WORKER_INTERVAL_SECONDS")
    agent_task_reconcile_worker_batch_size: int = Field(default=50, validation_alias="AGENT_TASK_RECONCILE_WORKER_BATCH_SIZE")
    # Auto-stop idle agents (scale their deployment to 0) to reclaim
    # resources; a message sent to a stopped assistant starts it again. Idle =
    # no user traffic (proxy/chat/task) for the threshold, and the runtime
    # itself saying it has had nothing in flight for that long: a turn that
    # runs on after the browser was closed is not idle. An assistant whose
    # runtime cannot say (an older image, a pod that does not answer) is only
    # stopped after AGENT_IDLE_STOP_UNVERIFIED_AFTER_SECONDS. An assistant an
    # enabled delegation rule dispatches to is never stopped for being idle.
    idle_agent_stop_worker_enabled: bool = Field(default=True, validation_alias="IDLE_AGENT_STOP_WORKER_ENABLED")
    idle_agent_stop_worker_initial_delay_seconds: int = Field(default=120, validation_alias="IDLE_AGENT_STOP_WORKER_INITIAL_DELAY_SECONDS")
    idle_agent_stop_worker_interval_seconds: int = Field(default=600, validation_alias="IDLE_AGENT_STOP_WORKER_INTERVAL_SECONDS")
    idle_agent_stop_worker_batch_size: int = Field(default=100, validation_alias="IDLE_AGENT_STOP_WORKER_BATCH_SIZE")
    agent_idle_stop_after_seconds: int = Field(default=3600, validation_alias="AGENT_IDLE_STOP_AFTER_SECONDS")  # 1 hour
    agent_idle_stop_unverified_after_seconds: int = Field(
        default=259200,  # 3 days
        validation_alias="AGENT_IDLE_STOP_UNVERIFIED_AFTER_SECONDS",
    )
    # Daily usage rollups (app/services/usage_rollup_service.py): the worker
    # recomputes the last USAGE_ROLLUP_WINDOW_DAYS days every interval and
    # prunes terminal executions older than EXECUTION_RETENTION_DAYS after
    # rolling them up (0 keeps every execution).
    usage_rollup_worker_enabled: bool = Field(default=True, validation_alias="USAGE_ROLLUP_WORKER_ENABLED")
    usage_rollup_worker_initial_delay_seconds: int = Field(default=60, validation_alias="USAGE_ROLLUP_WORKER_INITIAL_DELAY_SECONDS")
    usage_rollup_worker_interval_seconds: int = Field(default=3600, validation_alias="USAGE_ROLLUP_WORKER_INTERVAL_SECONDS")
    usage_rollup_window_days: int = Field(default=3, validation_alias="USAGE_ROLLUP_WINDOW_DAYS")
    execution_retention_days: int = Field(default=365, validation_alias="EXECUTION_RETENTION_DAYS")
    # A monthly credits guideline per member: above it the Usage panel and the
    # Context panel say so (0 = no guideline). A notice, not a limit.
    member_credit_notice_threshold: float = Field(default=0.0, validation_alias="MEMBER_CREDIT_NOTICE_THRESHOLD")
    # The error log (app/services/error_log_service.py), read by Administration >
    # Errors: failed or stale runs, assistants whose runtime failed, failed
    # connector tests, Portal responses of 500 or more and warnings or errors
    # from the Portal's own loggers. Rows older than ERROR_LOG_RETENTION_DAYS
    # (0 keeps them) and beyond ERROR_LOG_MAX_ROWS (0 = no cap) are pruned hourly.
    error_log_enabled: bool = Field(default=True, validation_alias="ERROR_LOG_ENABLED")
    error_log_retention_days: int = Field(default=90, validation_alias="ERROR_LOG_RETENTION_DAYS")
    error_log_max_rows: int = Field(default=50000, validation_alias="ERROR_LOG_MAX_ROWS")
    error_log_capture_level: str = Field(default="WARNING", validation_alias="ERROR_LOG_CAPTURE_LEVEL")
    agent_task_runtime_status_max_bytes: int = Field(default=2_000_000, validation_alias="AGENT_TASK_RUNTIME_STATUS_MAX_BYTES")
    agent_task_runtime_missing_stale_after_seconds: int = Field(default=300, validation_alias="AGENT_TASK_RUNTIME_MISSING_STALE_AFTER_SECONDS")
    agent_task_runtime_unreachable_stale_after_seconds: int = Field(default=300, validation_alias="AGENT_TASK_RUNTIME_UNREACHABLE_STALE_AFTER_SECONDS")

    # Connectors (docs/CONNECTORS_CONTRACT.md §8). The download URL points at
    # the EFP local bridge zip; empty falls back to the copy CI drops under
    # app/static/downloads/. The start URL is the first tab of the EFP browser
    # window whenever the bridge opens or reopens it: an absolute http(s) URL,
    # or a path resolved against this Portal's origin; empty opens the origin.
    connectors_enabled: bool = Field(default=True, validation_alias="CONNECTORS_ENABLED")
    # Whether a member may share a session with "anyone with the link" (no
    # sign-in). Off, the share dialog offers members only and existing
    # anyone-shares are served as members-only.
    session_share_anyone_enabled: bool = Field(default=True, validation_alias="SESSION_SHARE_ANYONE_ENABLED")
    local_bridge_download_url: str = Field(default="", validation_alias="LOCAL_BRIDGE_DOWNLOAD_URL")
    local_bridge_version: str = Field(default="", validation_alias="LOCAL_BRIDGE_VERSION")
    local_bridge_browser_start_url: str = Field(default="", validation_alias="LOCAL_BRIDGE_BROWSER_START_URL")

    # The account button at the bottom of the rail shows the member's picture
    # from the company photo directory, which serves
    # <host>/casual/square/<first four characters of the username>/<username>.jpg.
    # Only the host is deployment-specific (scheme optional, https assumed; it
    # has to be https when Portal is, or the browser blocks it as mixed content).
    # Empty shows the member's initials instead; so does a failed photo request.
    avatar_photo_host: str = Field(default="", validation_alias="AVATAR_PHOTO_HOST")

    # Apps (app/services/apps/): members register a directory of a GitHub
    # repository as a web app; the Portal reads it with the platform's service
    # account and hands it to the app host, a separate service in the cluster
    # that installs and runs it under APPS_PUBLIC_BASE_URL/{slug}/. Everything
    # is off (every route answers 404) unless APPS_ENABLED is true.
    # APPS_PUBLIC_BASE_URL is the app host as browsers reach it (a sibling
    # hostname of the Portal's), APPS_HOST_INTERNAL_URL its manager API as the
    # Portal reaches it inside the cluster, and APPS_HOST_API_TOKEN the one
    # shared secret used as a bearer token in both directions (empty rejects
    # every call from the host). APPS_ANYONE_ENABLED allows apps that need no
    # sign-in, each one approved by a system administrator. The daily credits
    # and tokens are what one app may spend of its owner's model provider
    # unless the app carries its own figures; APPS_SDK_RATE_PER_MINUTE limits
    # the SDK calls of one app token. APPS_GIT_AUTH_PAT reads the repositories
    # (empty = GIT_REPO_AUTH_PAT) through the GitHub REST API at
    # APPS_GITHUB_API_URL (https://<host>/api/v3 for GitHub Enterprise
    # Server); a code bundle larger than APPS_MAX_BUNDLE_MB is refused. A
    # deleted app's data stays on the host for APPS_DELETED_RETENTION_DAYS and
    # is then removed (0 keeps it for good).
    apps_enabled: bool = Field(default=False, validation_alias="APPS_ENABLED")
    apps_public_base_url: str = Field(default="", validation_alias="APPS_PUBLIC_BASE_URL")
    apps_host_internal_url: str = Field(default="", validation_alias="APPS_HOST_INTERNAL_URL")
    apps_host_api_token: str = Field(default="", validation_alias="APPS_HOST_API_TOKEN")
    apps_anyone_enabled: bool = Field(default=False, validation_alias="APPS_ANYONE_ENABLED")
    apps_default_daily_credits: float = Field(default=50.0, validation_alias="APPS_DEFAULT_DAILY_CREDITS")
    apps_default_daily_tokens: int = Field(default=2000000, validation_alias="APPS_DEFAULT_DAILY_TOKENS")
    apps_sdk_rate_per_minute: int = Field(default=120, validation_alias="APPS_SDK_RATE_PER_MINUTE")
    apps_git_auth_pat: str = Field(default="", validation_alias="APPS_GIT_AUTH_PAT")
    apps_github_api_url: str = Field(default="https://api.github.com", validation_alias="APPS_GITHUB_API_URL")
    apps_max_bundle_mb: int = Field(default=200, validation_alias="APPS_MAX_BUNDLE_MB")
    apps_deleted_retention_days: int = Field(default=30, validation_alias="APPS_DELETED_RETENTION_DAYS")
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
