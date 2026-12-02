"""The launch page of an app (``/apps/launch/{slug}``): the Portal's half of the sign-in hand-off.

The app host sends a visitor without a session of its own here
(docs/CONTRACTS.md, section 6.3). A member who is signed in and may open the
app goes straight back with a one-time code and never sees a page; one who is
not signed in goes through the Portal's sign-in first (company SSO directly
when it is on) and comes back here; one who may not open the app reads who
owns it. Only top-level redirects are used: the Portal offers no
credentialed cross-origin endpoint for this.

``next`` is where the visitor was going inside the app. Only a path under
``/{slug}/`` is ever passed on; the app host checks the same rule again.

``state`` is the value the app host bound to the visitor's browser before it
sent them here, and takes back with the code. A code goes only to a request
that carries one: a launch address without it (typed, kept, or made by
somebody who wants another person's browser to sign in as them) is answered
with the app's own address, where the host starts a hand-off of that
browser's own. The sign-in pages do not carry the state; a visitor who had
to sign in comes back here without it and takes that one extra step.

``/apps/launch`` without a slug is the same hand-off for the app center, the
page at the root of the apps address that lists what a member may open.

An app that works with each visitor's own model provider and connectors asks
the member first (app/services/apps/consent.py): instead of the code they get
a page that lists what the app would use of theirs, and the code follows
once they allow it (``POST /apps/launch/{slug}/consent``). The gateway sends
a member here again whenever the app asks for more than they allowed.

Also here: ``/app/admin/apps/panel``, the frame of Administration > Apps (the
rows come from the API, drawn by ``static/js/apps.js``).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from app import web as portal_web
from app.db import SessionLocal
from app.i18n import N_, t
from app.models.user import User
from app.repositories.app_repo import AppRepository
from app.services.apps import budget as app_budget
from app.services.apps import consent as app_consent
from app.services.apps import settings as apps_settings
from app.services.apps.access import HANDOFF_APP_CENTER, can_open, display_name_of, handoff_codes, safe_app_next
from app.services.authorization import is_system_admin

logger = logging.getLogger(__name__)

router = APIRouter(tags=["apps-pages"])

LAUNCH_PATH_PREFIX = "/apps/launch/"
CENTER_LAUNCH_PATH = "/apps/launch"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# The permission page is never drawn inside another page: a frame around it
# could put its button under whatever the member thinks they are clicking.
NO_FRAMES = {"Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY"}
# The form of the permission page is three short fields.
CONSENT_FORM_MAX_BYTES = 16 * 1024

# What the app host sends as ``state`` (docs/CONTRACTS.md, section 6.3).
_HANDOFF_STATE = re.compile(r"[A-Za-z0-9_-]{22,64}")

PAGE_MISSING = "missing"
PAGE_DENIED = "denied"
PAGE_UNAVAILABLE = "unavailable"


def launch_path(slug: str, next_path: str = "") -> str:
    """The launch page's own address, with ``next`` percent-encoded whole (what the sign-in pages accept as theirs)."""
    path = f"{LAUNCH_PATH_PREFIX}{slug}"
    if next_path and next_path != f"/{slug}/":
        path += f"?next={quote(next_path, safe='')}"
    return path


def _page(request: Request, kind: str, status_code: int, **context) -> Response:
    titles = {
        PAGE_MISSING: t("App not found"),
        PAGE_DENIED: t("No access to this app"),
        PAGE_UNAVAILABLE: t("Apps are not available"),
    }
    return portal_web.templates.TemplateResponse(
        "app_launch.html",
        {"request": request, "title": titles[kind], "kind": kind, **context},
        status_code=status_code,
        headers=dict(NO_STORE),
    )


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=302, headers=dict(NO_STORE))


def handoff_state(request: Request) -> str:
    """The state of the hand-off the app host started in this browser, or "" when the request carries none."""
    return _checked_state(request.query_params.get("state"))


def _checked_state(value: Any) -> str:
    text = value if isinstance(value, str) else ""
    return text if _HANDOFF_STATE.fullmatch(text) else ""


def _consent_page(request: Request, db, app, user, next_path: str, state: str, *, stale: bool = False) -> Response:
    """The page that asks a member whether the app may use their own model provider and connectors."""
    owner = db.get(User, app.owner_user_id)
    daily_credits, daily_tokens = app_budget.limits(app)
    base = apps_settings.public_base_url()
    return portal_web.templates.TemplateResponse(
        "app_consent.html",
        {
            "request": request,
            "title": t("Let {app} use your connectors?", app=app.name),
            "app_name": app.name,
            "owner_name": display_name_of(owner) if owner is not None else t("a member"),
            "username": display_name_of(user),
            "items": app_consent.asked_items(db, app, user),
            "daily_credits": f"{daily_credits:g}",
            "daily_tokens": f"{daily_tokens:,}",
            "action": f"{LAUNCH_PATH_PREFIX}{app.slug}/consent",
            "next_path": next_path,
            "state": state,
            "form_token": app_consent.form_token(app, user),
            "leave_url": f"{base}/" if base else "/app",
            "stale": stale,
        },
        status_code=200,
        headers={**NO_STORE, **NO_FRAMES},
    )


def _hand_off(app, user, base: str, next_path: str, state: str) -> RedirectResponse:
    """Send the member back to the app host with a one-time code (docs/CONTRACTS.md, section 6.3, step 2)."""
    code = handoff_codes.issue(app.id, user.id)
    return _redirect(f"{base}/_efp/callback?code={quote(code, safe='')}&next={quote(next_path, safe='')}&state={state}")


@router.get("/app/admin/apps/panel", response_class=HTMLResponse)
def admin_apps_panel(request: Request):
    """Administration > Apps: the frame of the panel, for system administrators.

    Only markup: the page fills it from ``GET /api/apps/admin/overview``
    (app/static/js/apps.js), which checks the role again for the data.
    """
    if not apps_settings.apps_enabled():
        raise HTTPException(status_code=404, detail=N_("Not found"))
    user = portal_web._current_user_from_cookie(request)
    if not user:
        raise HTTPException(status_code=401, detail=N_("Unauthorized"))
    if not is_system_admin(user):
        raise HTTPException(status_code=403, detail=N_("Forbidden"))
    return portal_web.templates.TemplateResponse("partials/admin_apps_panel.html", {"request": request})


@router.get("/apps/launch", response_class=HTMLResponse)
def launch_app_center(request: Request):
    """The app center's sign-in (docs/CONTRACTS.md, section 6.5).

    The apps address lists what a member may open, so it needs to know who
    is looking. A signed-in member goes straight back with a code that names
    them and no app; anybody else signs in first and comes back here.
    """
    if not apps_settings.apps_enabled():
        return _page(request, PAGE_MISSING, 404)
    user, reason = portal_web._session_user_access(request)
    if reason is not None and reason in portal_web.ACCESS_DENIED_REASONS:
        return portal_web._redirect_to_unauthorized()
    if user is None or reason is not None:
        sign_in = "/login/sso" if portal_web.sso_enabled() else "/login"
        return _redirect(f"{sign_in}?next={quote(CENTER_LAUNCH_PATH, safe='')}")
    base = apps_settings.public_base_url()
    if not base:
        return _page(request, PAGE_UNAVAILABLE, 503)
    state = handoff_state(request)
    if not state:
        # The apps address starts the hand-off, bound to the browser that asks.
        return _redirect(f"{base}/")
    code = handoff_codes.issue(HANDOFF_APP_CENTER, user.id)
    return _redirect(f"{base}/_efp/callback?code={quote(code, safe='')}&next=%2F&state={state}")


@router.get("/apps/launch/{slug}", response_class=HTMLResponse)
def launch_app(request: Request, slug: str):
    if not apps_settings.apps_enabled():
        return _page(request, PAGE_MISSING, 404)
    db = SessionLocal()
    try:
        app = AppRepository(db).get_by_slug(slug)
        if app is None:
            return _page(request, PAGE_MISSING, 404)
        next_path = safe_app_next(app.slug, request.query_params.get("next"))
        base = apps_settings.public_base_url()

        user, reason = portal_web._session_user_access(request)
        if reason is not None and reason in portal_web.ACCESS_DENIED_REASONS:
            # Signed in, but not (or no longer) on the allowlist.
            return portal_web._redirect_to_unauthorized()
        if user is None or reason is not None:
            if can_open(None, app, db) and base:
                # Open to anyone: there is nothing to sign in for.
                return _redirect(f"{base}{next_path}")
            sign_in = "/login/sso" if portal_web.sso_enabled() else "/login"
            return _redirect(f"{sign_in}?next={quote(launch_path(app.slug, next_path), safe='')}")

        if not can_open(user, app, db):
            owner = db.get(User, app.owner_user_id)
            return _page(
                request,
                PAGE_DENIED,
                403,
                app_name=app.name,
                owner_name=display_name_of(owner) if owner is not None else t("a member"),
                username=display_name_of(user),
            )
        if not base:
            return _page(request, PAGE_UNAVAILABLE, 503)
        state = handoff_state(request)
        if not state:
            # The app's address starts the hand-off, bound to the browser that asks.
            return _redirect(f"{base}{next_path}")
        if app_consent.needs_consent(db, app, user):
            return _consent_page(request, db, app, user, next_path, state)
        return _hand_off(app, user, base, next_path, state)
    finally:
        db.close()


def _first(fields: dict[str, list[str]], name: str) -> str:
    values = fields.get(name) or [""]
    return values[0]


def _allow(request: Request, slug: str, fields: dict[str, list[str]]) -> Response:
    """The answer to the permission page's form: store the permission, then the same hand-off a launch ends in."""
    db = SessionLocal()
    try:
        app = AppRepository(db).get_by_slug(slug)
        if app is None:
            return _page(request, PAGE_MISSING, 404)
        next_path = safe_app_next(app.slug, _first(fields, "next"))
        user, reason = portal_web._session_user_access(request)
        if reason is not None and reason in portal_web.ACCESS_DENIED_REASONS:
            return portal_web._redirect_to_unauthorized()
        if user is None or reason is not None:
            # The session ended while the page was open: sign in, and the launch page asks again.
            sign_in = "/login/sso" if portal_web.sso_enabled() else "/login"
            return _redirect(f"{sign_in}?next={quote(launch_path(app.slug, next_path), safe='')}")
        if not can_open(user, app, db):
            owner = db.get(User, app.owner_user_id)
            return _page(
                request,
                PAGE_DENIED,
                403,
                app_name=app.name,
                owner_name=display_name_of(owner) if owner is not None else t("a member"),
                username=display_name_of(user),
            )
        base = apps_settings.public_base_url()
        if not base:
            return _page(request, PAGE_UNAVAILABLE, 503)
        state = _checked_state(_first(fields, "state"))
        if app_consent.needs_consent(db, app, user):
            if not app_consent.form_token_matches(_first(fields, "token"), app, user):
                # Not the form this member was shown for what the app asks for
                # now (the page is an hour old, or the owner switched something
                # on meanwhile): nothing is stored, and the page is drawn again.
                return _consent_page(request, db, app, user, next_path, state, stale=True)
            app_consent.give(db, app, user)
            logger.info("apps: member %s allowed app %s to use their own settings", user.id, app.id)
        if not state:
            return _redirect(f"{base}{next_path}")
        return _hand_off(app, user, base, next_path, state)
    finally:
        db.close()


@router.post("/apps/launch/{slug}/consent", response_class=HTMLResponse)
async def allow_app(request: Request, slug: str):
    """The member allows the app to use their own model provider and connectors.

    Reached only by the form of the permission page: a post from a page of
    another origin is refused before it gets here
    (app/security/origin_guard.py), and one without the value that page was
    drawn with stores nothing.
    """
    if not apps_settings.apps_enabled():
        return _page(request, PAGE_MISSING, 404)
    body = await request.body()
    if len(body) > CONSENT_FORM_MAX_BYTES:
        raise HTTPException(status_code=413, detail=N_("Request too large"))
    try:
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=10)
    except (UnicodeDecodeError, ValueError):
        fields = {}
    return await run_in_threadpool(_allow, request, slug, fields)
