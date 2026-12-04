"""A member's connector settings in the shape the connectors' command-line tools read.

An assistant in a pod gets its tools' configuration from the runtime, which
turns the member's settings into it when the pod starts
(``build_tools_config_json`` in the runtime's
src/external_cli/profile_config.py). A tool on a member's own computer has
no runtime beside it, so the Portal does the same turn here and the desktop
app only writes the result to a file. **This is that function, by hand, in
this repository: change the two together**, the way
``instance_auth_headers`` (app/services/connector_http.py) already follows
the same sign-in rule.

It differs from the runtime's in three ways, all of them on purpose:

- One connector at a time. The app writes one file per connector that the
  member switched on, so a tool is handed its own connector's settings and
  no other's.
- No credential is in the result. Each is replaced by a reference,
  ``${EFPD_S1}``, which the tools resolve from their environment, and
  returned beside it; the app keeps those apart from the file.
- Nothing about how a *pod* reaches a system or where a pod keeps a file:
  the proxy the Proxy connector assigns, and AWS's kubeconfig path. On the
  member's computer the tool follows that computer's own proxy settings.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Mapping

from app.services import connector_http
from app.services.profile_secret_encryption import SENSITIVE_FIELD_NAMES

# The connectors whose rows are instances with an address and a credential.
INSTANCE_PRODUCTS = ("jira", "confluence", "jenkins", "nexus", "splunk")
# The two whose rows sign in by the Atlassian rule.
ATLASSIAN_PRODUCTS = ("jira", "confluence")
# Sections whose shape is the tools' own already.
VERBATIM_SECTIONS = ("pgsql", "aws")
# Per-instance fields handed to the tools unchanged.
INSTANCE_EXTRA_FIELDS = {
    "splunk": ("default_index", "default_earliest", "max_results", "app", "owner"),
}
# What only makes sense inside a pod (see the module's note).
POD_ONLY_KEYS = frozenset({"proxy", "kubeconfig_path"})
# Whole numbers in the tools' configuration. The tools read a file strictly,
# so a number that was stored as text is turned back into one.
INTEGER_FIELDS = frozenset({"port", "max_results", "max_rows", "statement_timeout_seconds", "session_duration_seconds"})
# Where AWS's own sign-in answers, for the app's choice of proxy.
AWS_STS_URL = "https://sts.amazonaws.com"
SECRET_PREFIX = "EFPD_S"


@dataclass
class Rendered:
    """One connector for the desktop app.

    ``config`` is the tools' configuration with that connector's section
    alone, or ``{}`` when the member has nothing usable for it. ``secrets``
    maps each reference in it to its value. ``hosts`` are the addresses the
    tools will call.
    """

    config: dict[str, Any] = field(default_factory=dict)
    secrets: dict[str, str] = field(default_factory=dict)
    hosts: list[str] = field(default_factory=list)


def render(connector: str, effective_config: Mapping[str, Any] | None) -> Rendered:
    """``connector`` of a member's effective settings, for the tools on their computer."""
    config = effective_config if isinstance(effective_config, Mapping) else {}
    out = Rendered()
    if connector in INSTANCE_PRODUCTS:
        section = _instance_section(config.get(connector), product=connector)
        if section:
            out.hosts = [row["base_url"] for row in section["instances"]]
    elif connector == "heet":
        section = _heet_section(config.get("heet"))
        if section and connector_http.heet_base_url():
            out.hosts = [connector_http.heet_base_url()]
    elif connector in VERBATIM_SECTIONS:
        section = _verbatim_section(config.get(connector))
        if section and connector == "aws":
            idp = _text(section.get("idp_url"))
            out.hosts = [url for url in (idp, AWS_STS_URL) if url.startswith(("https://", "http://"))]
    else:
        section = {}
    if not section:
        return Rendered()
    out.config = {connector: _without_secrets(section, out.secrets)}
    return out


# --- instances: jira, confluence, jenkins, nexus, splunk ------------------------------


def _instance_section(section: Any, *, product: str) -> dict[str, Any]:
    section = _with_instances(section, product=product)
    if not isinstance(section, dict) or section.get("enabled") is False:
        return {}
    rows = section.get("instances")
    if not isinstance(rows, list):
        return {}
    instances: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, raw in enumerate(rows, 1):
        if not isinstance(raw, dict) or raw.get("enabled") is False:
            continue
        base_url = _base_url(raw)
        if not base_url:
            continue
        row: dict[str, Any] = {
            "name": _unique_name(str(raw.get("name") or "").strip(), used, product, index),
            "base_url": base_url,
        }
        if product == "jira":
            api_version = "3" if _text(raw.get("api_version")) == "3" else "2"
            row["rest_path"] = str(raw.get("rest_path") or f"/rest/api/{api_version}")
            row["api_version"] = api_version
        else:
            row["rest_path"] = str(raw.get("rest_path") or _default_rest_path(product))
        for name in INSTANCE_EXTRA_FIELDS.get(product, ()):
            value = raw.get(name)
            if value is None or str(value).strip() == "":
                continue
            row[name] = _whole_number(name, value)
        auth = _auth(raw, product=product)
        if auth:
            row["auth"] = auth
        instances.append(row)
    if not instances:
        return {}
    preferred = str(section.get("default_instance") or "").strip()
    names = [row["name"] for row in instances]
    return {"default_instance": preferred if preferred in names else names[0], "instances": instances}


def _with_instances(section: Any, *, product: str) -> Any:
    """Jenkins sections saved before it had instances are one flat row: read it as a list of one."""
    if product != "jenkins" or not isinstance(section, dict) or isinstance(section.get("instances"), list):
        return section
    row = {key: value for key, value in section.items() if key not in ("enabled", "instances", "default_instance")}
    row["name"] = str(section.get("name") or "jenkins").strip() or "jenkins"
    return {**section, "instances": [row]}


def _default_rest_path(product: str) -> str:
    """The Atlassian tools address a REST base below the site; the others own their paths."""
    return "" if product in ("jenkins", "nexus", "splunk") else "/rest/api"


def _unique_name(name: str, used: set[str], product: str, index: int) -> str:
    candidate = base = name or f"{product}-{index}"
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _base_url(raw: Mapping[str, Any]) -> str:
    return _text(raw.get("base_url") or raw.get("baseUrl") or raw.get("url") or raw.get("uri")).rstrip("/")


def _auth(raw: Mapping[str, Any], *, product: str) -> dict[str, str]:
    """The credential of a row, as the tools name it.

    Jira and Confluence: a token decides it. On Atlassian Cloud a token is
    an API token, sent as Basic with the account email; anywhere else it is
    a Data Center personal access token, accepted as Bearer only, so the
    username is left out. Only a row with no token signs in with its
    username and password. Jenkins, Nexus and Splunk: a username with a
    password or with a token is Basic; a token alone is Bearer.
    """
    username = _text(raw.get("username"))
    password = _text(raw.get("password"))
    api_key = _text(raw.get("api_key") or raw.get("api_token"))
    token = _text(raw.get("token") or raw.get("access_token"))
    if product in ATLASSIAN_PRODUCTS:
        if api_key or token:
            if username and connector_http.is_atlassian_cloud(_base_url(raw)):
                return {"type": "basic_api_key", "username": username, "api_key": api_key or token}
            return {"type": "bearer_token", "token": token or api_key}
        if username and password:
            return {"type": "basic_password", "username": username, "password": password}
        return {}
    if username and password:
        return {"type": "basic_password", "username": username, "password": password}
    if username and (api_key or token):
        return {"type": "basic_api_key", "username": username, "api_key": api_key or token}
    if token or api_key:
        return {"type": "bearer_token", "token": token or api_key}
    return {}


# --- heet, pgsql, aws ---------------------------------------------------------------


def _heet_section(section: Any) -> dict[str, Any]:
    """HEET is one service whose address the tool carries: its section is the token."""
    if not isinstance(section, dict) or section.get("enabled") is False:
        return {}
    token = _text(section.get("token"))
    return {"token": token} if token else {}


def _verbatim_section(section: Any) -> dict[str, Any]:
    if not isinstance(section, dict) or section.get("enabled") is False:
        return {}
    copied = _for_a_computer(copy.deepcopy(section))
    # A section that is a switch and nothing else has nothing to run with.
    return copied if any(key != "enabled" for key in copied) else {}


def _for_a_computer(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {name: _for_a_computer(item, name) for name, item in value.items() if name not in POD_ONLY_KEYS}
    if isinstance(value, list):
        return [_for_a_computer(item) for item in value]
    return _whole_number(key, value)


def _whole_number(key: str, value: Any) -> Any:
    if key in INTEGER_FIELDS and isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return value


# --- credentials ------------------------------------------------------------------


def _without_secrets(value: Any, secrets: dict[str, str], key: str = "") -> Any:
    """``value`` with every credential replaced by a reference; the credentials land in ``secrets``."""
    if isinstance(value, dict):
        return {name: _without_secrets(item, secrets, str(name)) for name, item in value.items()}
    if isinstance(value, list):
        return [_without_secrets(item, secrets) for item in value]
    if key in SENSITIVE_FIELD_NAMES and isinstance(value, str) and value:
        name = f"{SECRET_PREFIX}{len(secrets) + 1}"
        secrets[name] = value
        return "${" + name + "}"
    return value


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()
