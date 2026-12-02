import json
import re
from urllib.parse import urlparse, urlunparse
from copy import deepcopy
from datetime import datetime

from pydantic import BaseModel, field_validator
from typing import Optional

from app.contracts.llm_catalog import (
    MAX_CONTEXT_SIZE,
    SUPPORTED_REASONING_EFFORTS,
    coerce_to_image_analysis_model,
    parse_max_steps,
)

ALLOWED_RUNTIME_PROFILE_SECTIONS = {
    "llm",
    "image_analysis",
    "proxy",
    "jira",
    "confluence",
    "github",
    "aws",
    "jenkins",
    "nexus",
    "splunk",
    "pgsql",
    "heet",
    "mobile-auto",
    "git",
    "debug",
}

# The troubleshooting CLIs (nexus, splunk, pgsql) share one section
# shape: an enabled flag, a default instance name and a list of named
# instances the assistant addresses with --instance.
TROUBLESHOOTING_INSTANCE_SECTIONS = ("nexus", "splunk", "pgsql")

# What the Portal names itself to HEET (the application-name header) when its
# Test button or an app's request reads it; the heet CLI sends the same. Keep
# equal to ApplicationName in engineering-flow-platform-tools
# (internal/heet/client.go).
HEET_APPLICATION_NAME = "efp"

PORTAL_MANAGED_FIELD_TREE = {
    "llm": {
        "provider": True,
        "model": True,
        "api_key": True,
        "base_url": True,
        "api_base": True,
        "baseURL": True,
        "endpoint": True,
        "temperature": True,
        "max_tokens": True,
        "reasoning_effort": True,
        "max_context_tokens": True,
        "max_steps": True,
        # Only per-user credentials are persisted. AI Platform endpoints and
        # transport headers come from app/config.py at runtime projection time.
        "ai_platform": {
            "auth": {
                "username": True,
                "password": True,
                "usercase": True,
            },
        },
    },
    # The Image analysis connector: inspect-image on AI Platform, whatever the
    # chat provider is. Its own switch, model and account; the endpoints come
    # from app/config.py when the runtime config is materialized.
    "image_analysis": {
        "enabled": True,
        "model": True,
        "ai_platform": {
            "auth": {
                "username": True,
                "password": True,
                "usercase": True,
            },
        },
    },
    "proxy": {
        "enabled": True,
        # Named proxies (sanitize_runtime_profile_proxy): the list, the one
        # the pod environment gets, and which proxy each connector uses. The
        # flat keys are the pre-list shape, upgraded on read.
        "default": True,
        "proxies": True,
        "assignments": True,
        "url": True,
        "username": True,
        "password": True,
        "no_proxy": True,
        "noProxy": True,
    },
    "jira": {
        "enabled": True,
        "instances": True,
    },
    "confluence": {
        "enabled": True,
        "instances": True,
    },
    "github": {
        "enabled": True,
        "api_token": True,
        "token": True,
        "access_token": True,
        "base_url": True,
        "api_base_url": True,
    },
    "aws": {
        "enabled": True,
        "username": True,
        "password": True,
        "domain": True,
        # aws-auth account matrix: which provider signs in, and one entry per
        # AWS account the CLI may assume a role in.
        "provider": True,
        "idp_url": True,
        "source_profile": True,
        "default_account": True,
        "default_region": True,
        "session_duration_seconds": True,
        "kubeconfig_path": True,
        "accounts": True,
        # Clusters reached through a private endpoint (AWS PrivateLink)
        # instead of the address describe-cluster reports.
        "eks_clusters": True,
    },
    "jenkins": {
        "enabled": True,
        "instances": True,
        "default_instance": True,
        # Legacy flat single-instance keys. They MUST stay in the tree: the tree
        # filter runs BEFORE sanitize_runtime_profile_jenkins, so dropping them
        # here would delete an unmigrated profile's Jenkins credentials before
        # the sanitizer ever gets a chance to fold them into instances[].
        "name": True,
        "url": True,
        "username": True,
        "password": True,
    },
    "nexus": {
        "enabled": True,
        "instances": True,
        "default_instance": True,
    },
    "splunk": {
        "enabled": True,
        "instances": True,
        "default_instance": True,
    },
    # HEET is one service at one address (HEET_BASE_URL, set where the Portal
    # is deployed), so a member's section is a token and nothing else.
    "heet": {
        "enabled": True,
        "token": True,
    },
    "pgsql": {
        "enabled": True,
        "instances": True,
        "default_instance": True,
        # What every instance shares: the connector's access policy and the
        # query budget (PGSQL_CONNECTOR_SETTINGS_PLAN.md).
        "access": True,
        "sslmode": True,
        "statement_timeout_seconds": True,
        "max_rows": True,
    },
    "mobile-auto": {
        "enabled": True,
        "default_provider": True,
        "state_dir": True,
        "artifacts_dir": True,
        "retention_hours": True,
        "defaults": {
            "platform": True,
            "network_mode": True,
            "idle_timeout_seconds": True,
            "new_command_timeout_seconds": True,
            "appium_version": True,
            "interactive_debugging": True,
            "video": True,
        },
        "browserstack": {
            "api_base_url": True,
            "appium_base_url": True,
            "username_env": True,
            "access_key_env": True,
            "username": True,
            "access_key": True,
            "verify_ssl": True,
            "ca_cert": True,
            "http_proxy": {
                "proxy_host": True,
                "proxy_port": True,
                "proxy_user_env": True,
                "proxy_pass_env": True,
                "no_proxy_hosts": True,
                "disable_proxy_discovery": True,
                "force_proxy": True,
            },
            "local": {
                "mode": True,
                "binary": True,
                "binary_env": True,
                "default_hold_minutes": True,
                "max_hold_minutes": True,
                "ready_timeout_seconds": True,
                "heartbeat_seconds": True,
                "force_local": True,
                "disable_proxy_discovery": True,
                "force_proxy": True,
                "proxy_host": True,
                "proxy_port": True,
                "proxy_user_env": True,
                "proxy_pass_env": True,
                "only_automate": True,
                "force": True,
                "include_hosts": True,
                "exclude_hosts": True,
            },
        },
    },
    "git": {
        "user": {
            "name": True,
            "email": True,
        },
    },
    "debug": {
        "enabled": True,
        "log_level": True,
    },
}

_TRUE_BOOL_VALUES = {"1", "true", "on", "yes", "y", "enabled"}
_FALSE_BOOL_VALUES = {"0", "false", "off", "no", "n", "disabled", ""}


def _runtime_profile_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if value is None:
        return False
    normalized = str(value).strip().lower()
    if normalized in _TRUE_BOOL_VALUES:
        return True
    if normalized in _FALSE_BOOL_VALUES:
        return False
    return False


def _filter_by_field_tree(data, field_tree):
    if field_tree is True:
        return deepcopy(data)
    if not isinstance(field_tree, dict) or not isinstance(data, dict):
        return None
    filtered: dict = {}
    for key, subtree in field_tree.items():
        if key not in data:
            continue
        value = _filter_by_field_tree(data[key], subtree)
        if value is None:
            continue
        filtered[key] = value
    return filtered


def normalize_runtime_profile_model_id_for_capabilities(value) -> str:
    """Normalize a runtime-profile model reference for capability checks only.

    Do not use this to rewrite the persisted model field.
    """
    model = str(value or "").strip().lower()
    if not model:
        return ""
    for sep in ("/", ":"):
        if sep in model:
            model = model.rsplit(sep, 1)[-1].strip()
    return model


def sanitize_runtime_profile_llm_oauth(value) -> dict:
    if not isinstance(value, dict):
        return {}
    oauth_type = str(value.get("type") or "oauth").strip()
    if oauth_type and oauth_type != "oauth":
        return {}
    access = str(value.get("access") or "").strip()
    refresh = str(value.get("refresh") or "").strip()
    if not refresh and access:
        refresh = access
    if not access and refresh:
        access = refresh
    if not access or not refresh:
        return {}
    try:
        expires = int(value.get("expires", 0))
    except (TypeError, ValueError):
        expires = 0
    if expires < 0:
        expires = 0
    sanitized = {"type": "oauth", "access": access, "refresh": refresh, "expires": expires}
    enterprise_url = str(value.get("enterpriseUrl") or "").strip()
    account_id = str(value.get("accountId") or "").strip()
    if enterprise_url:
        sanitized["enterpriseUrl"] = enterprise_url
    if account_id:
        sanitized["accountId"] = account_id
    return sanitized



def _first_nonblank_string(item: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        cleaned = str(item.get(key) or "").strip()
        if cleaned:
            return cleaned
    return ""


def sanitize_runtime_profile_external_instances(value, *, kind: str) -> list[dict]:
    if not isinstance(value, list):
        return []
    sanitized_instances: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        sanitized_item: dict = {}
        name = str(item.get("name") or "").strip()
        url = _first_nonblank_string(item, ("url", "base_url", "baseUrl", "uri")).rstrip("/")
        username = str(item.get("username") or item.get("email") or "").strip()
        password = str(item.get("password") or "").strip()
        token = _first_nonblank_string(item, ("token", "api_token", "access_token"))
        if not url:
            continue
        if name:
            sanitized_item["name"] = name
        sanitized_item["url"] = url
        if username:
            sanitized_item["username"] = username
        if password:
            sanitized_item["password"] = password
        if token:
            sanitized_item["token"] = token
        if "enabled" in item:
            sanitized_item["enabled"] = _runtime_profile_bool(item.get("enabled"))
        if kind == "jira":
            project = str(item.get("project") or item.get("project_key") or "").strip()
            if project:
                sanitized_item["project"] = project
            api_version = str(item.get("api_version") or "").strip()
            if api_version in {"2", "3"}:
                sanitized_item["api_version"] = api_version
        if kind == "confluence":
            space = str(item.get("space") or item.get("space_key") or "").strip()
            if space:
                sanitized_item["space"] = space
        if kind == "splunk":
            # app and owner are the Splunk namespace: with an app set, the CLI
            # addresses /servicesNS/<owner>/<app>/ instead of /services/, which
            # is how saved searches, macros and lookups defined in an app are
            # found. An owner is meaningless without an app, so it is dropped.
            for key in ("default_index", "default_earliest", "app", "owner"):
                cleaned = str(item.get(key) or "").strip()
                if cleaned:
                    sanitized_item[key] = cleaned
            if "app" not in sanitized_item:
                sanitized_item.pop("owner", None)
            max_results = sanitize_runtime_profile_bounded_int(
                item.get("max_results"), SPLUNK_MAX_RESULTS_MIN, SPLUNK_MAX_RESULTS_MAX
            )
            if max_results is not None:
                sanitized_item["max_results"] = max_results
        sanitized_instances.append(sanitized_item)
    return sanitized_instances


# What the splunk CLI accepts for --count, so a typo cannot ask for a million
# events; what psycopg accepts for sslmode (a plain "disable" is deliberately
# not offered).
SPLUNK_MAX_RESULTS_MIN = 1
SPLUNK_MAX_RESULTS_MAX = 10000
PGSQL_SSL_MODES = ("require", "verify-ca", "verify-full", "prefer")
PGSQL_DEFAULT_SSL_MODE = "require"
PGSQL_DEFAULT_PORT = 5432
# The query budget every PostgreSQL instance shares. Both are optional: the
# pgsql CLI falls back to 30 seconds and 5000 rows.
PGSQL_STATEMENT_TIMEOUT_MIN = 1
PGSQL_STATEMENT_TIMEOUT_MAX = 300
PGSQL_DEFAULT_STATEMENT_TIMEOUT = 30
PGSQL_MAX_ROWS_MIN = 1
PGSQL_MAX_ROWS_MAX = 100000
PGSQL_DEFAULT_MAX_ROWS = 5000
# The connector's access policy. read_only (the default when absent) makes
# the pgsql CLI refuse every command and statement that changes data or
# server state before it connects; read_write leaves that to the database
# role. It is the assistant's tool refusing, not the database: a read-only
# role or a replica is still what makes a database safe from any client.
PGSQL_ACCESS_READ_ONLY = "read_only"
PGSQL_ACCESS_READ_WRITE = "read_write"
PGSQL_ACCESS_MODES = (PGSQL_ACCESS_READ_ONLY, PGSQL_ACCESS_READ_WRITE)
PGSQL_DEFAULT_ACCESS = PGSQL_ACCESS_READ_ONLY
# The settings the section carries for every instance. A row saved before
# they existed may still carry them; the sanitizer lifts the row's values to
# the section once and drops them from the rows.
PGSQL_SHARED_FIELDS = ("sslmode", "statement_timeout_seconds", "max_rows")
_PGSQL_ACCESS_SPELLINGS = {
    "read_only": PGSQL_ACCESS_READ_ONLY, "readonly": PGSQL_ACCESS_READ_ONLY, "ro": PGSQL_ACCESS_READ_ONLY,
    "read_write": PGSQL_ACCESS_READ_WRITE, "readwrite": PGSQL_ACCESS_READ_WRITE, "rw": PGSQL_ACCESS_READ_WRITE,
}


def sanitize_runtime_profile_pgsql_access(value) -> str | None:
    """The canonical access policy for what a person or a form may spell
    (read-only, readonly, ro; read-write, readwrite, rw), or None."""
    if not isinstance(value, str):
        return None
    return _PGSQL_ACCESS_SPELLINGS.get(value.strip().lower().replace("-", "_"))
PORT_MIN = 1
PORT_MAX = 65535


def sanitize_runtime_profile_bounded_int(value, minimum: int, maximum: int) -> int | None:
    """Return ``value`` as an int inside [minimum, maximum], else None.

    Accepts the string a form posts as well as a JSON number; a bool is never a
    count, and neither is "12.5".
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if minimum <= parsed <= maximum:
        return parsed
    return None


def dedupe_runtime_profile_instances_by_name(instances: list[dict]) -> list[dict]:
    """Keep the rows that carry a name, one per name (case-insensitive, first wins).

    The troubleshooting CLIs address an instance with --instance <name>, so a
    nameless row can never be reached and two rows with one name would be
    ambiguous; both are dropped rather than stored half-usable.
    """
    kept: list[dict] = []
    seen: set[str] = set()
    for item in instances:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        kept.append(item)
    return kept


def sanitize_runtime_profile_named_instance_section(value, *, kind: str) -> dict:
    """Sanitize a nexus/splunk section: enabled, default_instance, instances[]."""
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    default_instance = str(value.get("default_instance") or "").strip()
    if default_instance:
        out["default_instance"] = default_instance
    if "instances" in value:
        out["instances"] = dedupe_runtime_profile_instances_by_name(
            sanitize_runtime_profile_external_instances(value.get("instances"), kind=kind)
        )
    return out


def sanitize_runtime_profile_nexus(value) -> dict:
    return sanitize_runtime_profile_named_instance_section(value, kind="nexus")


def sanitize_runtime_profile_splunk(value) -> dict:
    return sanitize_runtime_profile_named_instance_section(value, kind="splunk")


def sanitize_runtime_profile_heet(value) -> dict:
    """The HEET section: whether it is on, and the member's token.

    A section saved while HEET still had named instances keeps the token of
    its first usable row; the rows themselves, their addresses and
    application names are gone.
    """
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    token = str(value.get("token") or "").strip()
    if not token and isinstance(value.get("instances"), list):
        for item in value["instances"]:
            if isinstance(item, dict) and item.get("enabled", True) is not False:
                token = str(item.get("token") or "").strip()
                if token:
                    break
    if token:
        out["token"] = token
    return out


# The Proxy connector: a list of named proxies, the one the pod environment
# gets (``default``) and which proxy each connector uses (``assignments``:
# connector type -> proxy name, ``none`` for a direct connection, or absent to
# follow the default). See MULTI_PROXY_CONNECTOR_PLAN.md.
PROXY_ASSIGNABLE_CONNECTORS = (
    "llm", "image_analysis", "jira", "confluence", "github", "jenkins", "nexus", "heet", "aws", "splunk", "pgsql",
    "browserstack",
)
# Connectors whose tools only read the environment (aws CLI, kubectl, gh,
# git): they take the default proxy, and the panel shows their row with that
# one option. An assignment for them is dropped.
PROXY_DEFAULT_ONLY_CONNECTORS = ("aws", "github")
PROXY_ASSIGNMENT_NONE = "none"
PROXY_URL_SCHEMES = ("http", "https")
# A proxy name is what the dropdowns show and the assignments refer to. No
# dot, so a name can never be mistaken for a host.
PROXY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# What the flat pre-list shape (url/username/password/no_proxy) becomes.
PROXY_LEGACY_ENTRY_NAME = "default"
_PROXY_NONE_WORDS = frozenset({"none", "direct", "off"})


def sanitize_runtime_profile_proxy_name(value) -> str | None:
    text = str(value or "").strip()
    return text if PROXY_NAME_PATTERN.match(text) else None


def sanitize_runtime_profile_proxy_url(value) -> str | None:
    """An ``http://`` or ``https://`` proxy URL, or None when unusable.

    A bare ``host:port`` is an http proxy. Credentials in the URL are kept
    (the runtime hands the whole URL to the CONNECT request); a path, query or
    fragment is dropped.
    """
    text = str(value or "").strip()
    if not text or any(char.isspace() for char in text):
        return None
    raw = text if "://" in text else f"http://{text}"
    try:
        parsed = urlparse(raw)
    except ValueError:
        return None
    if parsed.scheme not in PROXY_URL_SCHEMES or not parsed.hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (PORT_MIN <= port <= PORT_MAX):
        return None
    host = parsed.hostname
    if ":" in host:
        host = f"[{host}]"
    userinfo = ""
    if parsed.username is not None:
        userinfo = parsed.username
        if parsed.password is not None:
            userinfo += ":" + parsed.password
        userinfo += "@"
    return f"{parsed.scheme}://{userinfo}{host}" + (f":{port}" if port is not None else "")


def sanitize_runtime_profile_pgsql_shared(field: str, value):
    """One shared setting in the shape the pgsql CLI reads, or None when
    unusable: an sslmode the CLI accepts, a timeout or row cap inside the
    Portal's bounds. Out of range means the CLI default applies, not an
    unusable budget being stored."""
    if field == "sslmode":
        text = str(value or "").strip().lower()
        return text if text in PGSQL_SSL_MODES else None
    if field == "statement_timeout_seconds":
        return sanitize_runtime_profile_bounded_int(value, PGSQL_STATEMENT_TIMEOUT_MIN, PGSQL_STATEMENT_TIMEOUT_MAX)
    if field == "max_rows":
        return sanitize_runtime_profile_bounded_int(value, PGSQL_MAX_ROWS_MIN, PGSQL_MAX_ROWS_MAX)
    return None


def sanitize_runtime_profile_pgsql_instances(value) -> list[dict]:
    """Return the usable PostgreSQL instance rows.

    A row needs a name, a host, a database and a username; the pgsql CLI cannot
    open a connection without them, so a row missing one is dropped rather than
    stored half-formed. The port is kept only when it is a real TCP port. The
    TLS mode, the query budget and the proxy are not a row's any more: the
    section carries the first three for every instance, and the runtime fills
    the row's ``proxy`` from the Proxy connector's assignment, so whatever a
    row still carries from before is dropped here (the section sanitizer lifts
    the budget first).
    """
    if not isinstance(value, list):
        return []
    instances: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        host = str(item.get("host") or item.get("hostname") or "").strip()
        database = str(item.get("database") or item.get("dbname") or "").strip()
        username = str(item.get("username") or item.get("user") or "").strip()
        if not (name and host and database and username):
            continue
        instance: dict = {"name": name, "host": host}
        port = sanitize_runtime_profile_bounded_int(item.get("port"), PORT_MIN, PORT_MAX)
        if port is not None:
            instance["port"] = port
        instance["database"] = database
        instance["username"] = username
        password = str(item.get("password") or "").strip()
        if password:
            instance["password"] = password
        if "enabled" in item:
            instance["enabled"] = _runtime_profile_bool(item.get("enabled"))
        instances.append(instance)
    return dedupe_runtime_profile_instances_by_name(instances)


def _lift_pgsql_shared_from_rows(field: str, rows, default_instance: str):
    """The value a section saved before the shared settings existed should
    start from: the default instance's row, else the first row that has a
    usable one."""
    if not isinstance(rows, list):
        return None
    ordered = [row for row in rows if isinstance(row, dict)]
    if default_instance:
        ordered.sort(key=lambda row: 0 if str(row.get("name") or "").strip() == default_instance else 1)
    for row in ordered:
        if field not in row:
            continue
        lifted = sanitize_runtime_profile_pgsql_shared(field, row.get(field))
        if lifted is not None:
            return lifted
    return None


def sanitize_runtime_profile_pgsql(value) -> dict:
    """The PostgreSQL section: the switch, the default instance, the settings
    every instance shares (``access``, ``sslmode``, ``statement_timeout_seconds``,
    ``max_rows``) and the rows.

    A shared setting the section does not mention is lifted once from the rows
    of a profile saved before it existed; a key the section carries, even as
    ``None`` (a blank field on the form), is the section's own answer. The rows
    then lose the per-row copies, so no hidden override survives.
    """
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    default_instance = str(value.get("default_instance") or "").strip()
    if default_instance:
        out["default_instance"] = default_instance
    access = sanitize_runtime_profile_pgsql_access(value.get("access"))
    if access is not None:
        out["access"] = access
    for field in PGSQL_SHARED_FIELDS:
        if field in value:
            shared = sanitize_runtime_profile_pgsql_shared(field, value.get(field))
        else:
            shared = _lift_pgsql_shared_from_rows(field, value.get("instances"), default_instance)
        if shared is not None:
            out[field] = shared
    if "instances" in value:
        out["instances"] = sanitize_runtime_profile_pgsql_instances(value.get("instances"))
    return out


TROUBLESHOOTING_SECTION_SANITIZERS = {
    "nexus": sanitize_runtime_profile_nexus,
    "splunk": sanitize_runtime_profile_splunk,
    "pgsql": sanitize_runtime_profile_pgsql,
}


def sanitize_runtime_profile_jira(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    if "instances" in value:
        out["instances"] = sanitize_runtime_profile_external_instances(value.get("instances"), kind="jira")
    return out


def sanitize_runtime_profile_confluence(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    if "instances" in value:
        out["instances"] = sanitize_runtime_profile_external_instances(value.get("instances"), kind="confluence")
    return out


JENKINS_DEFAULT_INSTANCE_NAME = "jenkins"

_JENKINS_SECTION_ONLY_KEYS = frozenset({"enabled", "instances", "default_instance", "automation"})


def normalize_jenkins_section_instances(value) -> list[dict]:
    """Return the raw (still unsanitized) per-instance dicts of a Jenkins section.

    Accepts both shapes:

    * the multi-instance ``{enabled, instances: [...]}`` shape Jira/Confluence
      have always used, and
    * the legacy flat ``{enabled, url, username, password}`` shape every Jenkins
      profile saved before the Portal grew a multi-instance Jenkins UI still
      carries.

    A legacy section is wrapped into a single instance named ``jenkins`` (unless
    the section names itself) so it keeps resolving to exactly the same tools
    instance downstream. Mirrors ``_normalized_product_config`` in the runtimes'
    ``external_cli/profile_config.py``.
    """
    if not isinstance(value, dict):
        return []
    instances = value.get("instances")
    if isinstance(instances, list):
        return [item for item in instances if isinstance(item, dict)]
    legacy = {key: item for key, item in value.items() if key not in _JENKINS_SECTION_ONLY_KEYS}
    if not _first_nonblank_string(legacy, ("url", "base_url", "baseUrl", "uri")):
        return []
    legacy["name"] = str(legacy.get("name") or JENKINS_DEFAULT_INSTANCE_NAME).strip() or JENKINS_DEFAULT_INSTANCE_NAME
    return [legacy]


def sanitize_runtime_profile_jenkins(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    default_instance = str(value.get("default_instance") or "").strip()
    if default_instance:
        out["default_instance"] = default_instance
    raw_instances = normalize_jenkins_section_instances(value)
    if raw_instances or isinstance(value.get("instances"), list):
        out["instances"] = sanitize_runtime_profile_external_instances(raw_instances, kind="jenkins")
    return out


def sanitize_runtime_profile_github(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    token = str(value.get("api_token") or value.get("token") or value.get("access_token") or "").strip()
    if token:
        out["api_token"] = token
    base_url = str(value.get("base_url") or value.get("api_base_url") or "").strip().rstrip("/")
    if base_url:
        out["base_url"] = base_url
    return out


# How the aws-auth CLI in the runtime signs in, first one the default.
# adfs-assume and saml2aws use the directory account (domain/username/password);
# assume-role starts from the credentials of an AWS CLI profile already present
# in the runtime.
AWS_AUTH_PROVIDERS = ("adfs-assume", "saml2aws", "assume-role")
# STS bounds for an assumed-role session: 15 minutes to 12 hours.
AWS_SESSION_DURATION_MIN_SECONDS = 900
AWS_SESSION_DURATION_MAX_SECONDS = 43200
AWS_ACCOUNT_ID_LENGTH = 12
# The regions a profile may name, anywhere a region is entered: the account
# rows, the section default, and the EKS private-endpoint rows. The Portal
# offers exactly these in its dropdowns and refuses anything else. The same
# list lives in app/static/js/chat_ui.js as AWS_REGIONS; a test holds the two
# equal.
AWS_REGIONS = ("ap-east-1", "eu-west-1", "us-east-1")
# Whose certificate answers at an EKS private endpoint: "cluster" when the
# endpoint passes TLS through to the API server (the cluster CA stays
# embedded), "system" when the endpoint terminates TLS with a certificate of
# its own that the runtime's trust store already holds (the embedded CA is
# removed). The runtime defaults an unset value to cluster.
AWS_EKS_SERVER_CA_MODES = ("cluster", "system")


def normalize_aws_account_id(value) -> str:
    """Return the account id as a 12-digit string, or "" when it is not one.

    Stored as a string on purpose: an id with leading zeros would lose them as
    a number, and the runtime compares it textually against role ARNs.
    """
    cleaned = str(value or "").strip()
    if len(cleaned) == AWS_ACCOUNT_ID_LENGTH and cleaned.isdigit():
        return cleaned
    return ""


def sanitize_runtime_profile_aws_regions(value) -> list[str]:
    """Normalize a region list that may arrive as a list or a typed string.

    The form posts one value per chosen option (joined into a comma-separated
    string on the way in); the JSON API and the runtime's canonical shape
    carry a list. Both end up as a de-duplicated list of the supported
    regions, in the order they were given; a region outside AWS_REGIONS is
    dropped, since no dropdown could have produced it.
    """
    if isinstance(value, str):
        raw_items = re.split(r"[,\s]+", value)
    elif isinstance(value, (list, tuple)):
        raw_items = list(value)
    else:
        return []
    regions: list[str] = []
    for item in raw_items:
        cleaned = str(item or "").strip().lower()
        if cleaned in AWS_REGIONS and cleaned not in regions:
            regions.append(cleaned)
    return regions


def sanitize_runtime_profile_aws_session_duration(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if AWS_SESSION_DURATION_MIN_SECONDS <= parsed <= AWS_SESSION_DURATION_MAX_SECONDS:
        return parsed
    return None


def sanitize_runtime_profile_aws_accounts(value) -> list[dict]:
    """Return the usable account rows of an aws section.

    A row needs a name (it becomes the AWS CLI profile the assistant passes as
    --profile) and a 12-digit account id; anything else is dropped rather than
    stored half-formed, because the runtime would refuse it anyway. Names are
    unique case-insensitively, the first occurrence wins.
    """
    if not isinstance(value, list):
        return []
    accounts: list[dict] = []
    seen_names: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        account_id = normalize_aws_account_id(item.get("account_id"))
        if not name or not account_id:
            continue
        name_key = name.lower()
        if name_key in seen_names:
            continue
        seen_names.add(name_key)
        account: dict = {"name": name, "account_id": account_id}
        for key in ("role", "role_arn", "profile"):
            cleaned = str(item.get(key) or "").strip()
            if cleaned:
                account[key] = cleaned
        regions = sanitize_runtime_profile_aws_regions(item.get("regions"))
        if regions:
            account["regions"] = regions
        if "enabled" in item:
            account["enabled"] = _runtime_profile_bool(item.get("enabled"))
        accounts.append(account)
    return accounts


def normalize_eks_private_endpoint(value) -> str:
    """Return a private endpoint as an https URL without a trailing slash, or "".

    A bare host is accepted and given the scheme. Anything that is not https,
    has no host, or carries credentials comes back empty, because kubectl
    could not use it as an API server address.
    """
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return ""
    return urlunparse(("https", parsed.netloc, parsed.path.rstrip("/"), "", "", ""))


def sanitize_runtime_profile_aws_eks_clusters(value) -> list[dict]:
    """Return the usable private-endpoint rows of an aws section.

    A row needs an account, a cluster name and an https address; anything else
    is dropped rather than stored half-formed, since the runtime could not
    match it to a cluster. The account is stored as given, a matrix name or a
    12-digit id, the two forms aws-auth accepts. It is not checked against the
    matrix here: the settings form does that with a message the member sees,
    and a row whose account was renamed later is harmless, it matches nothing.
    """
    if not isinstance(value, list):
        return []
    rows: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        account = str(item.get("account") or "").strip()
        cluster = str(item.get("cluster") or "").strip()
        endpoint = normalize_eks_private_endpoint(item.get("private_endpoint"))
        if not account or not cluster or not endpoint:
            continue
        region = str(item.get("region") or "").strip().lower()
        if region and region not in AWS_REGIONS:
            # A row scoped to a region no dropdown offers is half-formed.
            continue
        key = (normalize_aws_account_id(account) or account.lower(), region, cluster)
        if key in seen:
            continue
        seen.add(key)
        row: dict = {"account": account, "cluster": cluster, "private_endpoint": endpoint}
        if region:
            row["region"] = region
        tls_server_name = str(item.get("tls_server_name") or "").strip()
        if tls_server_name:
            row["tls_server_name"] = tls_server_name
        server_ca = str(item.get("server_ca") or "").strip().lower()
        if server_ca in AWS_EKS_SERVER_CA_MODES:
            row["server_ca"] = server_ca
        if "enabled" in item:
            row["enabled"] = _runtime_profile_bool(item.get("enabled"))
        rows.append(row)
    return rows


def sanitize_runtime_profile_aws(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    provider = str(value.get("provider") or "").strip().lower()
    if provider in AWS_AUTH_PROVIDERS:
        out["provider"] = provider
    for key in (
        "domain",
        "username",
        "password",
        "idp_url",
        "source_profile",
        "default_account",
        "default_region",
        "kubeconfig_path",
    ):
        cleaned = str(value.get(key) or "").strip()
        if cleaned:
            out[key] = cleaned
    if out.get("default_region"):
        out["default_region"] = out["default_region"].lower()
        if out["default_region"] not in AWS_REGIONS:
            out.pop("default_region")
    session_duration = sanitize_runtime_profile_aws_session_duration(value.get("session_duration_seconds"))
    if session_duration is not None:
        out["session_duration_seconds"] = session_duration
    # The key is kept whenever it was sent, so an empty list can clear the
    # matrix; a section that never mentioned accounts stays without the key.
    if "accounts" in value:
        out["accounts"] = sanitize_runtime_profile_aws_accounts(value.get("accounts"))
    # The same rule for the private-endpoint rows: kept whenever sent, so an
    # empty list clears them.
    if "eks_clusters" in value:
        out["eks_clusters"] = sanitize_runtime_profile_aws_eks_clusters(value.get("eks_clusters"))
    return out


def _proxy_no_proxy_text(item: dict) -> str:
    raw = item.get("no_proxy")
    if raw is None or not str(raw).strip():
        raw = item.get("noProxy")
    return str(raw or "").strip() if isinstance(raw, str) else ""


def sanitize_runtime_profile_proxy_entry(item, taken: set[str] | None = None) -> dict | None:
    """One named proxy, or None when it has no usable name or URL (or the name is taken)."""
    if not isinstance(item, dict):
        return None
    name = sanitize_runtime_profile_proxy_name(item.get("name"))
    url = sanitize_runtime_profile_proxy_url(item.get("url"))
    if not name or not url or (taken is not None and name in taken):
        return None
    entry: dict = {"name": name, "url": url}
    for key in ("username", "password"):
        cleaned = str(item.get(key) or "").strip()
        if cleaned:
            entry[key] = cleaned
    no_proxy = _proxy_no_proxy_text(item)
    if no_proxy:
        entry["no_proxy"] = no_proxy
    return entry


def sanitize_runtime_profile_proxy(value) -> dict:
    """The Proxy connector in its named-proxies shape, whatever shape it came in.

    ``proxies`` keeps the usable entries (a name, a URL; the first of two rows
    with the same name), ``default`` names one of them (the first when the
    stored name is gone), and ``assignments`` keeps only known connectors
    that point at an existing proxy or at ``none``; a connector whose tools
    only read the environment never gets one. A row saved before named
    proxies existed, with the flat url/username/password/no_proxy keys and no
    list, becomes one proxy named ``default``.
    """
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    entries: list[dict] = []
    taken: set[str] = set()
    raw_entries = value.get("proxies")
    if isinstance(raw_entries, list):
        for item in raw_entries:
            entry = sanitize_runtime_profile_proxy_entry(item, taken)
            if entry:
                entries.append(entry)
                taken.add(entry["name"])
    if not entries:
        legacy_url = sanitize_runtime_profile_proxy_url(value.get("url"))
        if legacy_url:
            legacy: dict = {"name": PROXY_LEGACY_ENTRY_NAME, "url": legacy_url}
            for key in ("username", "password"):
                cleaned = str(value.get(key) or "").strip()
                if cleaned:
                    legacy[key] = cleaned
            no_proxy = _proxy_no_proxy_text(value)
            if no_proxy:
                legacy["no_proxy"] = no_proxy
            entries.append(legacy)
            taken.add(PROXY_LEGACY_ENTRY_NAME)
    if entries:
        out["proxies"] = entries
        default = str(value.get("default") or "").strip()
        out["default"] = default if default in taken else entries[0]["name"]
    assignments: dict = {}
    raw_assignments = value.get("assignments")
    if isinstance(raw_assignments, dict):
        for key, raw_choice in raw_assignments.items():
            connector = str(key or "").strip()
            if connector not in PROXY_ASSIGNABLE_CONNECTORS or connector in PROXY_DEFAULT_ONLY_CONNECTORS:
                continue
            choice = str(raw_choice or "").strip()
            if choice.lower() in _PROXY_NONE_WORDS:
                assignments[connector] = PROXY_ASSIGNMENT_NONE
            elif choice in taken:
                assignments[connector] = choice
    if assignments:
        out["assignments"] = assignments
    return out


def _sanitize_runtime_profile_positive_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _sanitize_runtime_profile_string_list(value) -> list[str]:
    if isinstance(value, str):
        raw_items = value.split(",")
    elif isinstance(value, list):
        raw_items = value
    else:
        return []
    items: list[str] = []
    for item in raw_items:
        cleaned = str(item or "").strip()
        if cleaned:
            items.append(cleaned)
    return items


def _sanitize_mobile_http_proxy(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    for key in ("proxy_host", "proxy_user_env", "proxy_pass_env"):
        cleaned = str(value.get(key) or "").strip()
        if cleaned:
            out[key] = cleaned
    proxy_port = _sanitize_runtime_profile_positive_int(value.get("proxy_port"))
    if proxy_port is not None:
        out["proxy_port"] = proxy_port
    no_proxy_hosts = _sanitize_runtime_profile_string_list(value.get("no_proxy_hosts"))
    if no_proxy_hosts:
        out["no_proxy_hosts"] = no_proxy_hosts
    for key in ("disable_proxy_discovery", "force_proxy"):
        if key in value:
            out[key] = _runtime_profile_bool(value.get(key))
    return out


def _sanitize_mobile_local(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    mode = str(value.get("mode") or "").strip().lower()
    if mode in {"managed", "external"}:
        out["mode"] = mode
    for key in ("binary", "binary_env", "proxy_host", "proxy_user_env", "proxy_pass_env"):
        cleaned = str(value.get(key) or "").strip()
        if cleaned:
            out[key] = cleaned
    for key in ("default_hold_minutes", "max_hold_minutes", "ready_timeout_seconds", "heartbeat_seconds", "proxy_port"):
        parsed = _sanitize_runtime_profile_positive_int(value.get(key))
        if parsed is not None:
            out[key] = parsed
    for key in ("force_local", "disable_proxy_discovery", "force_proxy", "only_automate", "force"):
        if key in value:
            out[key] = _runtime_profile_bool(value.get(key))
    for key in ("include_hosts", "exclude_hosts"):
        hosts = _sanitize_runtime_profile_string_list(value.get(key))
        if hosts:
            out[key] = hosts
    return out


def sanitize_runtime_profile_mobile(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    default_provider = str(value.get("default_provider") or "").strip().lower()
    if default_provider:
        out["default_provider"] = default_provider
    for key in ("state_dir", "artifacts_dir"):
        cleaned = str(value.get(key) or "").strip()
        if cleaned:
            out[key] = cleaned
    retention = _sanitize_runtime_profile_positive_int(value.get("retention_hours"))
    if retention is not None:
        out["retention_hours"] = retention

    defaults = value.get("defaults")
    if isinstance(defaults, dict):
        defaults_out: dict = {}
        platform = str(defaults.get("platform") or "").strip().lower()
        if platform in {"android", "ios"}:
            defaults_out["platform"] = platform
        network_mode = str(defaults.get("network_mode") or "").strip().lower()
        if network_mode in {"public", "private-managed", "private-external"}:
            defaults_out["network_mode"] = network_mode
        for key in ("idle_timeout_seconds", "new_command_timeout_seconds"):
            parsed = _sanitize_runtime_profile_positive_int(defaults.get(key))
            if parsed is not None:
                defaults_out[key] = parsed
        version = str(defaults.get("appium_version") or "").strip()
        version_parts = version.split(".")
        if len(version_parts) == 3 and all(part.isdigit() for part in version_parts):
            defaults_out["appium_version"] = version
        for key in ("interactive_debugging", "video"):
            if key in defaults:
                defaults_out[key] = _runtime_profile_bool(defaults.get(key))
        if defaults_out:
            out["defaults"] = defaults_out

    browserstack = value.get("browserstack")
    if isinstance(browserstack, dict):
        bs_out: dict = {}
        for key in ("api_base_url", "appium_base_url", "username_env", "access_key_env", "username", "access_key", "ca_cert"):
            cleaned = str(browserstack.get(key) or "").strip()
            if cleaned:
                bs_out[key] = cleaned.rstrip("/") if key.endswith("_url") else cleaned
        if "verify_ssl" in browserstack:
            bs_out["verify_ssl"] = _runtime_profile_bool(browserstack.get("verify_ssl"))
        http_proxy = _sanitize_mobile_http_proxy(browserstack.get("http_proxy"))
        if http_proxy:
            bs_out["http_proxy"] = http_proxy
        local = _sanitize_mobile_local(browserstack.get("local"))
        if local:
            bs_out["local"] = local
        if bs_out:
            out["browserstack"] = bs_out
    return out


def sanitize_runtime_profile_git(value) -> dict:
    if not isinstance(value, dict):
        return {}
    user = value.get("user")
    if not isinstance(user, dict):
        return {}
    out_user: dict = {}
    for key in ("name", "email"):
        cleaned = str(user.get(key) or "").strip()
        if cleaned:
            out_user[key] = cleaned
    return {"user": out_user} if out_user else {}


def sanitize_runtime_profile_debug(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    if "enabled" in value:
        out["enabled"] = _runtime_profile_bool(value.get("enabled"))
    log_level = str(value.get("log_level") or "").strip().upper()
    if log_level in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        out["log_level"] = log_level
    return out


IMAGE_ANALYSIS_AUTH_FIELDS = ("username", "password", "usercase")


def sanitize_runtime_profile_image_analysis(value) -> dict:
    """The Image analysis connector: the switch, the model and the AI Platform account.

    ``enabled`` is a bool and ``model`` always one the connector offers
    (``IMAGE_ANALYSIS_MODELS``; anything else, a Copilot auto id included,
    becomes the connector's default);
    the account keeps its non-blank fields, trimmed. A section that says
    nothing (no switch, no model, no account) stays empty and is dropped. The
    section does not look at ``llm``: it is kept whatever the chat provider is.
    """
    if not isinstance(value, dict):
        return {}
    ai_platform = value.get("ai_platform")
    source_auth = ai_platform.get("auth") if isinstance(ai_platform, dict) else None
    source_auth = source_auth if isinstance(source_auth, dict) else {}
    auth = {
        key: cleaned
        for key in IMAGE_ANALYSIS_AUTH_FIELDS
        if (cleaned := str(source_auth.get(key) or "").strip())
    }
    model = str(value.get("model") or "").strip()
    if "enabled" not in value and not model and not auth:
        return {}
    out: dict = {
        "enabled": _runtime_profile_bool(value.get("enabled")),
        "model": coerce_to_image_analysis_model(model),
    }
    if auth:
        out["ai_platform"] = {"auth": auth}
    return out


def sanitize_runtime_profile_config_dict(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    top_level = {key: value for key, value in data.items() if key in ALLOWED_RUNTIME_PROFILE_SECTIONS}
    sanitized = _filter_by_field_tree(top_level, PORTAL_MANAGED_FIELD_TREE) or {}
    llm = sanitized.get("llm")

    if isinstance(llm, dict):
        llm_copy = llm.copy()
        for key in ("base_url", "api_base", "baseURL", "endpoint"):
            if key in llm_copy:
                cleaned = str(llm_copy.get(key) or "").strip()
                if cleaned:
                    llm_copy[key] = cleaned
                else:
                    llm_copy.pop(key, None)
        # Temperature is not a Copilot-managed knob; never persist it.
        llm_copy.pop("temperature", None)
        api_key = str(llm_copy.get("api_key") or "").strip()
        if api_key:
            llm_copy["api_key"] = api_key
        else:
            llm_copy.pop("api_key", None)
        llm_copy.pop("oauth", None)
        llm_copy.pop("oauth_by_runtime", None)
        reasoning_effort = str(llm_copy.get("reasoning_effort") or "").strip().lower()
        if reasoning_effort in SUPPORTED_REASONING_EFFORTS:
            llm_copy["reasoning_effort"] = reasoning_effort
        else:
            llm_copy.pop("reasoning_effort", None)
        raw_context = llm_copy.get("max_context_tokens")
        try:
            max_context_tokens = None if isinstance(raw_context, bool) else int(raw_context)
        except (TypeError, ValueError):
            max_context_tokens = None
        # Any whole number up to the ladder's top is kept: the forms and the
        # override validation decide what may be stored (a model's catalog
        # window, 400K say, sits between the presets), the runtime clamps to
        # the model, and this sanitizer also runs where no catalog is loaded
        # (a cold worker projecting the runtime config), so it must not drop
        # a size that was valid when it was saved.
        if isinstance(max_context_tokens, int) and 0 < max_context_tokens <= MAX_CONTEXT_SIZE:
            llm_copy["max_context_tokens"] = max_context_tokens
        else:
            llm_copy.pop("max_context_tokens", None)
        # The step limit is a whole number within the form's range or nothing:
        # a blank one means "the default", never 0 or "unlimited".
        max_steps = parse_max_steps(llm_copy.get("max_steps"))
        if max_steps is not None:
            llm_copy["max_steps"] = max_steps
        else:
            llm_copy.pop("max_steps", None)
        # The retired llm.vision block is never kept: image analysis is a
        # connector of its own now, in the image_analysis section.
        llm_copy.pop("vision", None)
        llm = llm_copy

    if isinstance(llm, dict):
        sanitized["llm"] = llm
    if "image_analysis" in sanitized:
        sanitized["image_analysis"] = sanitize_runtime_profile_image_analysis(sanitized.get("image_analysis"))
    if "jira" in sanitized:
        sanitized["jira"] = sanitize_runtime_profile_jira(sanitized.get("jira"))
    if "confluence" in sanitized:
        sanitized["confluence"] = sanitize_runtime_profile_confluence(sanitized.get("confluence"))
    if "github" in sanitized:
        sanitized["github"] = sanitize_runtime_profile_github(sanitized.get("github"))
    if isinstance(top_level.get("heet"), dict):
        # Read before the field tree filtered it: a section stored while HEET
        # had named instances keeps its token in rows the tree no longer lets
        # through.
        sanitized["heet"] = sanitize_runtime_profile_heet(top_level["heet"])
    if "aws" in sanitized:
        sanitized["aws"] = sanitize_runtime_profile_aws(sanitized.get("aws"))
    if "jenkins" in sanitized:
        sanitized["jenkins"] = sanitize_runtime_profile_jenkins(sanitized.get("jenkins"))
    for section, sanitizer in TROUBLESHOOTING_SECTION_SANITIZERS.items():
        if section in sanitized:
            sanitized[section] = sanitizer(sanitized.get(section))
    if "mobile-auto" in sanitized:
        sanitized["mobile-auto"] = sanitize_runtime_profile_mobile(sanitized.get("mobile-auto"))
    if "proxy" in sanitized:
        sanitized["proxy"] = sanitize_runtime_profile_proxy(sanitized.get("proxy"))
    if "git" in sanitized:
        sanitized["git"] = sanitize_runtime_profile_git(sanitized.get("git"))
    if "debug" in sanitized:
        sanitized["debug"] = sanitize_runtime_profile_debug(sanitized.get("debug"))
    return {key: value for key, value in sanitized.items() if not (isinstance(value, dict) and not value)}


def parse_runtime_profile_config_json(raw: str | None, *, fallback_to_empty: bool = False) -> dict:
    text = (raw or "").strip() or "{}"
    try:
        decoded = json.loads(text)
    except json.JSONDecodeError:
        if fallback_to_empty:
            return {}
        raise ValueError("config_json must be valid JSON")

    if not isinstance(decoded, dict):
        if fallback_to_empty:
            return {}
        raise ValueError("config_json must decode to a JSON object")

    try:
        return sanitize_runtime_profile_config_dict(decoded)
    except ValueError:
        if fallback_to_empty:
            return {}
        raise


def dump_runtime_profile_config_json(data: dict) -> str:
    return json.dumps(sanitize_runtime_profile_config_dict(data))


def _strip_url_credentials(url: str) -> str:
    """The URL without its user info, for a public view."""
    text = str(url or "").strip()
    if "@" not in text:
        return text
    try:
        parsed = urlparse(text if "://" in text else f"http://{text}")
    except ValueError:
        return text
    if parsed.username is None:
        return text
    hostport = parsed.netloc.rsplit("@", 1)[-1]
    return parsed._replace(netloc=hostport).geturl()


def redact_runtime_profile_config_for_public_response(config: dict) -> dict:
    redacted = deepcopy(config) if isinstance(config, dict) else {}
    llm = redacted.get("llm")
    if isinstance(llm, dict):
        llm["api_key_present"] = bool(str(llm.pop("api_key", "")).strip())
        llm.pop("oauth", None)
        llm.pop("oauth_by_runtime", None)
        ai_platform = llm.get("ai_platform")
        if isinstance(ai_platform, dict):
            auth = ai_platform.get("auth")
            if isinstance(auth, dict):
                auth["password_present"] = bool(str(auth.pop("password", "")).strip())
                auth["token_present"] = bool(str(auth.pop("token", "")).strip())
    image_analysis = redacted.get("image_analysis")
    if isinstance(image_analysis, dict):
        # Always says whether a password is stored, and never carries it.
        ai_platform = image_analysis.get("ai_platform")
        ai_platform = ai_platform if isinstance(ai_platform, dict) else {}
        auth = ai_platform.get("auth")
        auth = auth if isinstance(auth, dict) else {}
        auth["password_present"] = bool(str(auth.pop("password", "")).strip())
        ai_platform["auth"] = auth
        image_analysis["ai_platform"] = ai_platform
    github = redacted.get("github")
    if isinstance(github, dict):
        token_values = [str(github.pop(key, "")).strip() for key in ("api_token", "token", "access_token")]
        token_present = any(token_values)
        github["api_token_present"] = token_present
    heet = redacted.get("heet")
    if isinstance(heet, dict):
        # A section stored while HEET had named instances carries its token
        # in the rows; neither they nor the token leave.
        token = sanitize_runtime_profile_heet(heet).get("token", "")
        for key in ("token", "instances", "default_instance"):
            heet.pop(key, None)
        heet["token_present"] = bool(token)
    aws = redacted.get("aws")
    if isinstance(aws, dict):
        aws["password_present"] = bool(str(aws.pop("password", "")).strip())
    mobile = redacted.get("mobile-auto")
    if isinstance(mobile, dict):
        browserstack = mobile.get("browserstack")
        if isinstance(browserstack, dict):
            browserstack["access_key_present"] = bool(str(browserstack.pop("access_key", "")).strip())
    proxy = redacted.get("proxy")
    if isinstance(proxy, dict):
        proxy["password_present"] = bool(str(proxy.pop("password", "")).strip())
        if isinstance(proxy.get("url"), str):
            proxy["url"] = _strip_url_credentials(proxy["url"])
        entries = proxy.get("proxies")
        if isinstance(entries, list):
            rows = [entry for entry in entries if isinstance(entry, dict)]
            for entry in rows:
                entry["password_present"] = bool(str(entry.pop("password", "")).strip())
                if isinstance(entry.get("url"), str):
                    entry["url"] = _strip_url_credentials(entry["url"])
            # The top-level flag keeps meaning what it meant for the single
            # proxy: whether the default one (the first, when the stored name
            # is gone) has a password.
            default_name = str(proxy.get("default") or "")
            default_entry = next((entry for entry in rows if str(entry.get("name") or "") == default_name), None)
            if default_entry is None and rows:
                default_entry = rows[0]
            if default_entry is not None and default_entry.get("password_present"):
                proxy["password_present"] = True
    for section in ("jira", "confluence", "jenkins", *TROUBLESHOOTING_INSTANCE_SECTIONS):
        cfg = redacted.get(section)
        if not isinstance(cfg, dict):
            continue
        # An unmigrated Jenkins section still carries top-level credentials.
        # Strip them here too so a legacy-shaped config can never leak a secret
        # just because it has not been re-saved through the instances[] form.
        if any(key in cfg for key in ("password", "token", "api_token", "access_token")):
            cfg["password_present"] = bool(str(cfg.pop("password", "")).strip())
            # Materialize before any(): a generator would short-circuit and
            # leave the remaining secret keys in the response.
            legacy_tokens = [str(cfg.pop(key, "")).strip() for key in ("token", "api_token", "access_token")]
            cfg["token_present"] = any(legacy_tokens)
        instances = cfg.get("instances")
        if not isinstance(instances, list):
            continue
        redacted_instances = []
        for inst in instances:
            if not isinstance(inst, dict):
                continue
            inst_copy = inst.copy()
            inst_copy["password_present"] = bool(str(inst_copy.pop("password", "")).strip())
            token_values = [str(inst_copy.pop(key, "")).strip() for key in ("token", "api_token", "access_token")]
            # A PostgreSQL row signs in with a password only; saying
            # token_present: false on it would suggest a token it cannot take.
            if section != "pgsql":
                inst_copy["token_present"] = any(token_values)
            redacted_instances.append(inst_copy)
        cfg["instances"] = redacted_instances
    return redacted


def validate_runtime_profile_config_json(value: str | None) -> str:
    raw = (value or "{}").strip() or "{}"
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("config_json must be valid JSON") from exc

    if not isinstance(decoded, dict):
        raise ValueError("config_json must decode to a JSON object")

    return dump_runtime_profile_config_json(decoded)


class RuntimeProfileUpdateRequest(BaseModel):
    """Replace the member's connector settings in one call (API clients).

    ``connector_modes`` sets, per connector type, whether it follows the
    administrator's Default connectors (``system``) or the values in
    ``config_json`` (``custom``). A section written with values that differ
    from the Default connectors makes its connector custom either way.
    """

    config_json: Optional[str] = None
    connector_modes: Optional[dict[str, str]] = None

    @field_validator("config_json", mode="before")
    @classmethod
    def _validate_optional_config(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_runtime_profile_config_json(value)


class RuntimeProfileResponse(BaseModel):
    id: str
    owner_user_id: int
    # The effective settings: the row with every connector in system mode read
    # from the administrator's Default connectors.
    config_json: str
    connector_modes: dict[str, str] = {}
    revision: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True
