"""Names shared with the app host and the SDK (docs/CONTRACTS.md, section 1)."""

from __future__ import annotations

import re
import secrets

from app.i18n import N_
from app.services.apps.errors import AppConflict, AppValidationError
from app.services.work_visibility import VISIBILITY_PLATFORM, VISIBILITY_PRIVATE, VISIBILITY_PUBLIC

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
SLUG_MAX_LENGTH = 40
RESERVED_SLUGS = frozenset(
    {"_efp", "api", "app", "apps", "admin", "assets", "auth", "efp", "health", "login", "logout", "portal", "static", "www"}
)

VISIBILITY_ANYONE = "anyone"
APP_VISIBILITIES = (VISIBILITY_PRIVATE, VISIBILITY_PUBLIC, VISIBILITY_PLATFORM, VISIBILITY_ANYONE)

APP_TYPES = ("fastapi", "flask", "streamlit", "gradio", "command", "static")

DESIRED_RUNNING = "running"
DESIRED_STOPPED = "stopped"

RELEASE_KIND_DEPLOY = "deploy"
RELEASE_KIND_ROLLBACK = "rollback"
RELEASE_QUEUED = "queued"
RELEASE_RUNNING = "running"
RELEASE_SUCCEEDED = "succeeded"
RELEASE_FAILED = "failed"
RELEASE_ACTIVE_STATUSES = (RELEASE_QUEUED, RELEASE_RUNNING)

# What an owner may turn on for an app, all of it kept in one list
# (``apps.connectors_enabled``). Two kinds of thing are in it:
#
# - the proxied connectors (docs/CONTRACTS.md, section 9.3): the app sends
#   HTTP requests to the owner's connector through the SDK API, read-only
#   unless the owner also allows writing (``apps.connectors_write``);
# - the capabilities: something done for the app that is no system it sends
#   requests to. There is no address an app could call and nothing to write
#   to, so a capability is never listed among an app's connectors, is never
#   proxied and never has a write flag.
APP_CONNECTOR_TYPES = ("jira", "confluence", "github", "jenkins", "nexus", "splunk", "heet")
# The proxied connectors an app may only ever read: HEET, which nothing in the
# platform writes to (its CLI sends GET alone). Such a connector is never in
# ``apps.connectors_write`` and has no write switch. Held equal to
# ``connector_proxy.READ_ONLY``, which refuses the request itself.
APP_READ_ONLY_CONNECTOR_TYPES = ("heet",)
# Image analysis (section 9.4): questions about images, answered by the model
# of the owner's Image analysis connector.
APP_IMAGE_ANALYSIS = "image_analysis"
# Local bridge (section 6.7): the app's pages use the computer of the person
# who has them open, through EFP Bridge on that computer. Nothing of it
# passes through the Portal: the Portal keeps the owner's switch and tells
# the app host, whose gateway tells the app's pages.
APP_LOCAL_BRIDGE = "local_bridge"
APP_CAPABILITY_TYPES = (APP_IMAGE_ANALYSIS, APP_LOCAL_BRIDGE)
# The capabilities that use nothing of anybody's Portal settings: no model
# provider, no connector, no account. A visitor is not asked for them on the
# Portal's permission page (app/services/apps/consent.py); the Local bridge
# asks on the app's own page, and its answer is kept on the visitor's
# computer.
APP_SETTINGS_FREE_TYPES = (APP_LOCAL_BRIDGE,)
APP_ENABLED_TYPES = APP_CONNECTOR_TYPES + APP_CAPABILITY_TYPES


def proxied_connectors(enabled: object) -> list[str]:
    """The proxied connectors among what is turned on for an app, in the order they are stored."""
    return [str(item) for item in (enabled if isinstance(enabled, (list, tuple)) else []) if item in APP_CONNECTOR_TYPES]


def has_capability(enabled: object, capability: str) -> bool:
    """Whether ``capability`` (one of ``APP_CAPABILITY_TYPES``) is turned on in an app's list."""
    return capability in APP_CAPABILITY_TYPES and capability in (enabled if isinstance(enabled, (list, tuple)) else [])

# Whose model provider and connectors an app's calls run on
# (``apps.connectors_from``): the owner's, or those of the member who is using
# the app. One choice for the whole app, made beside who may open it; an app
# open to anyone is always the owner's, since a visitor without an account
# has no settings of their own.
CONNECTORS_FROM_OWNER = "owner"
CONNECTORS_FROM_VISITOR = "visitor"
APP_CONNECTORS_FROM = (CONNECTORS_FROM_OWNER, CONNECTORS_FROM_VISITOR)


def connectors_from(app: object) -> str:
    """``owner`` or ``visitor``: whose settings the app's calls run on, as it is in force.

    An app open to anyone is the owner's whatever is stored.
    """
    if str(getattr(app, "visibility", "") or "") == VISIBILITY_ANYONE:
        return CONNECTORS_FROM_OWNER
    stored = str(getattr(app, "connectors_from", "") or "").strip().lower()
    return CONNECTORS_FROM_VISITOR if stored == CONNECTORS_FROM_VISITOR else CONNECTORS_FROM_OWNER


# Why an app is disabled when nobody took it down: its owner lost access.
DISABLED_OWNER_INACTIVE = "owner_inactive"

# Owner-defined environment variables (docs/CONTRACTS.md, section 8).
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_RESERVED_NAMES = frozenset({"PORT", "HOME", "TMPDIR", "PATH"})
ENV_RESERVED_PREFIX = "EFP_"
# Names the dynamic loader and the C library read before any code of the app
# runs: with one of them an owner chooses what a process of the host loads,
# whichever user that process runs as. The host refuses the same list.
ENV_LOADER_PREFIX = "LD_"
ENV_LOADER_NAMES = frozenset({"GCONV_PATH", "GLIBC_TUNABLES"})
ENV_MAX_VARIABLES = 100
ENV_MAX_VALUE_LENGTH = 8192
APP_TOKEN_ENV = "EFP_APP_TOKEN"


def is_valid_slug(slug: str) -> bool:
    return bool(SLUG_RE.match(slug or "")) and slug not in RESERVED_SLUGS


def check_slug(slug: str) -> str:
    """``slug`` when it follows the rule and is not reserved; an AppValidationError otherwise."""
    value = str(slug or "").strip()
    if not SLUG_RE.match(value):
        raise AppValidationError(
            N_("The address may hold 3 to 40 lowercase letters, digits and hyphens, and must start and end with a letter or a digit."),
            code="slug_invalid",
        )
    if value in RESERVED_SLUGS:
        raise AppValidationError(N_("The address {slug} is reserved. Choose another one."), code="slug_reserved", slug=value)
    return value


def slugify(name: str) -> str:
    """A slug made of ``name``: lowercase ASCII letters and digits, the rest as single hyphens.

    May come back empty or too short (a name with no ASCII letters); the
    caller then falls back to a generated one.
    """
    lowered = str(name or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug[:SLUG_MAX_LENGTH].strip("-")


def generated_slug() -> str:
    return f"app-{secrets.token_hex(4)}"


def slug_taken_error(slug: str) -> AppConflict:
    return AppConflict(N_("The address {slug} is already taken. Choose another one."), code="slug_taken", slug=slug)
