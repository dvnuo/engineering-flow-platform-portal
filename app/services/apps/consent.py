"""A member's permission for an app to use their own model provider and connectors.

An app whose owner chose "each person's own" (``apps.connectors_from =
"visitor"``, app/services/apps/names.py) runs every call on the settings of
the member who is using it. That member is asked first, once, on the app's
launch page (app/apps_pages.py): the page lists what the owner turned on for
the app, and agreeing stores that list (``app_consents.scope_json``).

The permission covers the app for as long as

- the app asks for no more than the member agreed to (a connector switched
  on later, or writing allowed later, asks again), and
- the app still belongs to the owner the member agreed with.

The owner needs none for their own app, and an app that uses nothing has
nothing to ask for. A member takes a permission back on the app's page in
the Portal; from that moment the app's calls for them are refused, whatever
grant it still holds (app/api/app_sdk.py).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.app import AppConsent
from app.services.apps.names import (
    APP_CONNECTOR_TYPES,
    APP_ENABLED_TYPES,
    APP_IMAGE_ANALYSIS,
    APP_READ_ONLY_CONNECTOR_TYPES,
    APP_SETTINGS_FREE_TYPES,
    CONNECTORS_FROM_VISITOR,
    connectors_from,
)

# The model provider as an item of what an app uses: the Portal's own name
# for that connector (the settings page ``/app#/connectors/llm``).
LLM = "llm"

# What a member reads on the permission page and in the SDK's messages. The
# same names the app's own page gives them (app/static/js/apps.js).
LABELS = {
    LLM: "Model provider",
    "jira": "Jira",
    "confluence": "Confluence",
    "github": "GitHub",
    "jenkins": "Jenkins",
    "nexus": "Nexus",
    "splunk": "Splunk",
    "heet": "HEET",
    APP_IMAGE_ANALYSIS: "Image analysis",
}

# How long the form of the permission page can be sent after it was drawn.
FORM_MAX_AGE_SECONDS = 3600
_FORM_SALT = "app-consent-form"


def label(kind: str) -> str:
    return LABELS.get(kind, str(kind))


def settings_path(kind: str) -> str:
    """Where a member sets up one of these in the Portal, as a path of the Portal's own."""
    return f"/app#/connectors/{kind}"


def settings_url(kind: str) -> Optional[str]:
    """``settings_path`` as an address an app can link to; None when the Portal does not know its own address."""
    base = str(getattr(get_settings(), "base_uri", "") or "").strip().rstrip("/")
    return base + settings_path(kind) if base.startswith(("http://", "https://")) else None


# --- what an app asks for ---------------------------------------------------------------


def required_scope(app: Any) -> dict[str, Any]:
    """What the owner turned on for the app that runs on somebody's settings: ``{"llm": bool, "uses": [...], "write": [...]}``, each list sorted.

    The Local bridge is not in it: it uses nothing of a member's settings in
    the Portal, and the member is asked about it on the app's own page.
    """
    enabled = [
        item
        for item in (getattr(app, "connectors_enabled", None) or [])
        if item in APP_ENABLED_TYPES and item not in APP_SETTINGS_FREE_TYPES
    ]
    write = [
        item
        for item in (getattr(app, "connectors_write", None) or [])
        if item in enabled and item in APP_CONNECTOR_TYPES and item not in APP_READ_ONLY_CONNECTOR_TYPES
    ]
    return {"llm": bool(getattr(app, "llm_enabled", False)), "uses": sorted(set(enabled)), "write": sorted(set(write))}


def asks_for_anything(scope: dict[str, Any]) -> bool:
    return bool(scope.get("llm")) or bool(scope.get("uses"))


def covers(given: Any, required: dict[str, Any]) -> bool:
    """Whether a stored permission still covers what the app asks for now."""
    if not isinstance(given, dict):
        return False
    if required.get("llm") and not given.get("llm"):
        return False
    uses = given.get("uses") if isinstance(given.get("uses"), list) else []
    write = given.get("write") if isinstance(given.get("write"), list) else []
    return set(required.get("uses") or []) <= set(uses) and set(required.get("write") or []) <= set(write)


def scope_digest(scope: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


# --- the stored permission ------------------------------------------------------------


def consent_of(db: Session, app_id: str, user_id: int) -> Optional[AppConsent]:
    return db.execute(
        select(AppConsent).where(AppConsent.app_id == str(app_id), AppConsent.user_id == int(user_id))
    ).scalar_one_or_none()


def has_consent(db: Session, app: Any, user_id: int) -> bool:
    """Whether the member's permission is there and still covers the app; the owner's own app needs none."""
    if int(user_id) == int(app.owner_user_id):
        return True
    required = required_scope(app)
    if not asks_for_anything(required):
        return True
    row = consent_of(db, app.id, user_id)
    return row is not None and int(row.owner_user_id) == int(app.owner_user_id) and covers(row.scope, required)


def needs_consent(db: Session, app: Any, user: Any) -> bool:
    """Whether ``user`` has to be asked before they use ``app``: only on an app that uses each visitor's own settings."""
    if connectors_from(app) != CONNECTORS_FROM_VISITOR or user is None:
        return False
    return not has_consent(db, app, int(user.id))


def current_consent(db: Session, app: Any, user_id: int) -> Optional[AppConsent]:
    """The member's permission while it is in force for the app, else None (the owner has none to show)."""
    if connectors_from(app) != CONNECTORS_FROM_VISITOR or int(user_id) == int(app.owner_user_id):
        return None
    row = consent_of(db, app.id, user_id)
    if row is None or int(row.owner_user_id) != int(app.owner_user_id) or not covers(row.scope, required_scope(app)):
        return None
    return row


def give(db: Session, app: Any, user: Any) -> AppConsent:
    """Store the member's permission for what the app asks for now, replacing an earlier one."""
    scope_text = json.dumps(required_scope(app), sort_keys=True, separators=(",", ":"))
    for _attempt in range(2):
        row = consent_of(db, app.id, user.id)
        if row is None:
            row = AppConsent(app_id=str(app.id), user_id=int(user.id), owner_user_id=int(app.owner_user_id), scope_json=scope_text)
        else:
            row.owner_user_id = int(app.owner_user_id)
            row.scope_json = scope_text
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            # Two tabs agreed at the same moment: the second finds the first one's row.
            db.rollback()
            continue
        db.refresh(row)
        return row
    raise RuntimeError("the permission could not be stored")


def withdraw(db: Session, app_id: str, user_id: int) -> bool:
    """Take the member's permission back; whether there was one."""
    result = db.execute(delete(AppConsent).where(AppConsent.app_id == str(app_id), AppConsent.user_id == int(user_id)))
    db.commit()
    return bool(result.rowcount)


def forget_app(db: Session, app_id: str) -> None:
    """Drop every permission given to an app (it changed hands). The caller commits."""
    db.execute(delete(AppConsent).where(AppConsent.app_id == str(app_id)))


# --- what the permission page shows ------------------------------------------------------


def member_config(db: Session, user: Any) -> dict:
    """A member's effective settings: their model provider and connectors as their assistants get them."""
    from app.services.runtime_profile_service import RuntimeProfileService

    if user is None:
        return {}
    service = RuntimeProfileService(db)
    return service.effective_config_for(service.get_or_create_for_user(user))


def is_set_up(config: dict, kind: str) -> bool:
    """Whether a call of this kind could be attempted with ``config``; says nothing about the other side accepting it."""
    from app.services.app_sdk import connector_proxy, image_analysis, llm_gateway

    if kind == LLM:
        return llm_gateway.is_configured(config)
    if kind == APP_IMAGE_ANALYSIS:
        return image_analysis.configured_model(config) is not None
    return connector_proxy.describe(config, kind) is not None


def asked_items(db: Session, app: Any, user: Any) -> list[dict[str, Any]]:
    """What the app would use of ``user``'s: ``{"kind", "label", "write", "ready", "settings_path"}`` each, the model provider first."""
    scope = required_scope(app)
    kinds = ([LLM] if scope["llm"] else []) + [item for item in APP_ENABLED_TYPES if item in scope["uses"]]
    config = member_config(db, user) if kinds else {}
    return [
        {
            "kind": kind,
            "label": label(kind),
            "write": kind in scope["write"],
            "ready": is_set_up(config, kind),
            "settings_path": settings_path(kind),
        }
        for kind in kinds
    ]


# --- the form of the permission page --------------------------------------------------------


def _form_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(str(get_settings().secret_key or ""), salt=_FORM_SALT)


def form_token(app: Any, user: Any) -> str:
    """What the page's form sends back: this member, this app, and what the page listed.

    Only a page the Portal drew for the member carries one, and a page of
    another origin cannot read it: a request that agrees on a member's behalf
    without them having seen the page has none to send.
    """
    return _form_serializer().dumps({"a": str(app.id), "u": int(user.id), "s": scope_digest(required_scope(app))})


def form_token_matches(token: Any, app: Any, user: Any) -> bool:
    """Whether ``token`` is of a page drawn for this member and this app, listing what the app asks for now."""
    if not isinstance(token, str) or not token or len(token) > 1024:
        return False
    try:
        data = _form_serializer().loads(token, max_age=FORM_MAX_AGE_SECONDS)
    except BadSignature:
        return False
    if not isinstance(data, dict):
        return False
    return data.get("a") == str(app.id) and data.get("u") == int(user.id) and data.get("s") == scope_digest(required_scope(app))
