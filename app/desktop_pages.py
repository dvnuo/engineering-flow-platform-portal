"""The pages a member sees for the desktop app: approving a sign-in, and the computers signed in.

``/desktop/authorize`` is opened by the desktop app in the member's browser
(app/services/desktop/signin.py tells the whole exchange). The member reads
which computer asks and allows it; the answer goes to that computer and
nowhere else. ``/desktop/devices`` lists the computers a member signed in on
and ends any of them, which is how a lost computer is cut off.

Both forms post to this origin only (app/security/origin_guard.py refuses a
post from another site's page) and carry a value made for this member; the
pages are never drawn inside a frame.
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.db import SessionLocal
from app.i18n import N_
from app.security.session_cookie import cookies_are_hardened
from app.services.apps.access import display_name_of
from app.services.desktop import catalogue, signin, tokens
import app.web as portal_web

logger = logging.getLogger(__name__)

router = APIRouter(tags=["desktop-pages"])

AUTHORIZE_PATH = "/desktop/authorize"
DEVICES_PATH = "/desktop/devices"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# A frame around either page could put its button under whatever the member
# thinks they are clicking.
NO_FRAMES = {"Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY"}
FORM_MAX_BYTES = 16 * 1024


def _require_desktop() -> None:
    if not catalogue.desktop_enabled():
        raise HTTPException(status_code=404, detail=N_("Not found"))


def _redirect(url: str, status_code: int = 302) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status_code, headers=dict(NO_STORE))


def _sign_in_first(path: str, asked: Optional[signin.SignInRequest] = None) -> RedirectResponse:
    """To the Portal's sign-in and back to ``path``; a sign-in request waits in a cookie meanwhile."""
    sign_in = "/login/sso" if portal_web.sso_enabled() else "/login"
    response = _redirect(f"{sign_in}?next={quote(path, safe='')}")
    if asked is not None:
        response.set_cookie(
            signin.REQUEST_COOKIE,
            signin.park(asked),
            max_age=signin.REQUEST_MAX_AGE,
            path=AUTHORIZE_PATH,
            httponly=True,
            samesite="lax",
            secure=cookies_are_hardened(),
        )
    return response


def _page(request: Request, template: str, context: dict, status_code: int = 200) -> Response:
    return portal_web.templates.TemplateResponse(
        template,
        {"request": request, **context},
        status_code=status_code,
        headers={**NO_STORE, **NO_FRAMES},
    )


def _not_a_request(request: Request) -> Response:
    return _page(request, "desktop_authorize.html", {"title": "EFP Desktop", "kind": "invalid"}, 400)


def _approval_page(request: Request, user, asked: signin.SignInRequest, *, stale: bool = False) -> Response:
    response = _page(
        request,
        "desktop_authorize.html",
        {
            "title": "EFP Desktop",
            "kind": "ask",
            "asked": asked,
            "fields": asked.fields(),
            "form_token": signin.form_token(user.id, asked),
            "action": AUTHORIZE_PATH,
            "devices_path": DEVICES_PATH,
            "username": display_name_of(user),
            "stale": stale,
        },
    )
    # The request is on the page now; the cookie it waited in has done its work.
    response.delete_cookie(signin.REQUEST_COOKIE, path=AUTHORIZE_PATH)
    return response


def _viewer(request: Request):
    """``(member, None)``, or ``(None, where to send the browser instead)`` when nobody may look."""
    user, reason = portal_web._session_user_access(request)
    if reason is not None and reason in portal_web.ACCESS_DENIED_REASONS:
        return None, portal_web._redirect_to_unauthorized()
    if user is None or reason is not None:
        return None, None
    return user, None


async def _form(request: Request) -> dict[str, str]:
    body = await request.body()
    if len(body) > FORM_MAX_BYTES:
        raise HTTPException(status_code=413, detail=N_("Request too large"))
    try:
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=10)
    except (UnicodeDecodeError, ValueError):
        fields = {}
    return {name: (values or [""])[0] for name, values in fields.items()}


# --- approving a sign-in ------------------------------------------------------------


@router.get(AUTHORIZE_PATH, response_class=HTMLResponse)
def authorize_page(request: Request):
    _require_desktop()
    if request.query_params:
        asked = signin.parse_request(request.query_params)
    else:
        # Back from signing in to the Portal: the request waited in a cookie.
        asked = signin.parked(request.cookies.get(signin.REQUEST_COOKIE))
    if asked is None:
        return _not_a_request(request)
    user, elsewhere = _viewer(request)
    if elsewhere is not None:
        return elsewhere
    if user is None:
        return _sign_in_first(AUTHORIZE_PATH, asked)
    return _approval_page(request, user, asked)


def _answer(request: Request, fields: dict[str, str]) -> Response:
    asked = signin.parse_request(fields)
    if asked is None:
        return _not_a_request(request)
    user, elsewhere = _viewer(request)
    if elsewhere is not None:
        return elsewhere
    if user is None:
        # The session ended while the page was open: sign in, and the page asks again.
        return _sign_in_first(AUTHORIZE_PATH, asked)
    if fields.get("answer") != "allow":
        return _redirect(asked.callback(error="denied"), 303)
    if not signin.form_token_matches(fields.get("token"), user.id, asked):
        # Not the form this member was shown for this request, or an hour
        # old: nothing is issued, and the page is drawn again.
        return _approval_page(request, user, asked, stale=True)
    logger.info("desktop: member %s approved a sign-in", user.id)
    return _redirect(asked.callback(code=signin.new_code(user.id, asked)), 303)


@router.post(AUTHORIZE_PATH, response_class=HTMLResponse)
async def answer_request(request: Request):
    """The member's answer. Allow sends a code to the app on their own computer; anything else tells it no."""
    _require_desktop()
    fields = await _form(request)
    return await run_in_threadpool(_answer, request, fields)


# --- the computers signed in --------------------------------------------------------


def _devices(request: Request, *, removed: bool = False) -> Response:
    user, elsewhere = _viewer(request)
    if elsewhere is not None:
        return elsewhere
    if user is None:
        return _sign_in_first(DEVICES_PATH)
    db = SessionLocal()
    try:
        rows = [
            {
                "id": row.id,
                "name": row.device_name,
                "created": row.created_at.isoformat(timespec="seconds") + "Z" if row.created_at else "",
                "used": row.last_used_at.isoformat(timespec="seconds") + "Z" if row.last_used_at else "",
            }
            for row in tokens.list_for(db, user.id)
        ]
    finally:
        db.close()
    return _page(
        request,
        "desktop_devices.html",
        {
            "title": "EFP Desktop",
            "devices": rows,
            "action": f"{DEVICES_PATH}/remove",
            "form_token": signin.devices_token(user.id),
            "username": display_name_of(user),
            "removed": removed,
            "idle_days": tokens.IDLE_DAYS,
        },
    )


@router.get(DEVICES_PATH, response_class=HTMLResponse)
def devices_page(request: Request):
    _require_desktop()
    return _devices(request, removed=request.query_params.get("removed") == "1")


def _remove(request: Request, fields: dict[str, str]) -> Response:
    user, elsewhere = _viewer(request)
    if elsewhere is not None:
        return elsewhere
    if user is None:
        return _sign_in_first(DEVICES_PATH)
    try:
        token_id = int(fields.get("id") or "", 10)
    except ValueError:
        token_id = 0
    removed = False
    if token_id and signin.devices_token_matches(fields.get("token"), user.id):
        db = SessionLocal()
        try:
            removed = tokens.revoke_by_id(db, user.id, token_id)
        finally:
            db.close()
        if removed:
            logger.info("desktop: member %s removed a computer", user.id)
    return _redirect(f"{DEVICES_PATH}?removed=1" if removed else DEVICES_PATH, 303)


@router.post(f"{DEVICES_PATH}/remove", response_class=HTMLResponse)
async def remove_device(request: Request):
    """End one of the member's own sign-ins: that computer's app is signed out at its next call."""
    _require_desktop()
    fields = await _form(request)
    return await run_in_threadpool(_remove, request, fields)
