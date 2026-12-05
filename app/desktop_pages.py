"""The desktop app's pages: getting the app, approving a sign-in, the computers signed in, and the releases an administrator pulls.

``/desktop/download`` offers the app to anyone who can reach the Portal: the
app is of use without an account here, and the files it links to
(app/api/desktop.py) never asked for one. It is also where an installed app
sends its user for a newer build.
``/desktop/authorize`` is opened by the desktop app in the member's browser
(app/services/desktop/signin.py tells the whole exchange). The member reads
which computer asks and allows it; the answer goes to that computer and
nowhere else. ``/desktop/devices`` lists the computers a member signed in on
and ends any of them, which is how a lost computer is cut off.
``/desktop/releases`` is a system administrator's: it pulls the app and its
tools from their GitHub releases (app/services/desktop/pull.py), and is there
whether or not the Portal has anything for the desktop app yet, since a pull
is one way to get it.

The forms post to this origin only (app/security/origin_guard.py refuses a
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
from app.services.authorization import is_system_admin
from app.services.desktop import catalogue, platforms, pull, release as app_release, signin, store, tokens
import app.web as portal_web

logger = logging.getLogger(__name__)

router = APIRouter(tags=["desktop-pages"])

DOWNLOAD_PATH = "/desktop/download"
AUTHORIZE_PATH = "/desktop/authorize"
DEVICES_PATH = "/desktop/devices"
RELEASES_PATH = "/desktop/releases"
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


# --- getting the app ----------------------------------------------------------------


def _downloads() -> list[dict]:
    """The app as the Portal has it for each platform, in the platforms' order."""
    return [
        {"platform": found.platform, "label": platforms.label(found.platform), "version": found.version, "url": f"/api/desktop/release/{found.path.name}"}
        for found in (app_release.current(platform) for platform in platforms.PLATFORMS)
        if found is not None
    ]


@router.get(DOWNLOAD_PATH, response_class=HTMLResponse)
def download_page(request: Request):
    """The app, for anyone: nobody is asked to sign in, and nothing on the page is a member's."""
    downloads = _downloads()
    if not downloads and not catalogue.desktop_enabled():
        raise HTTPException(status_code=404, detail=N_("Not found"))
    user, _ = _viewer(request)
    sign_in = "/login/sso" if portal_web.sso_enabled() else "/login"
    return _page(
        request,
        "desktop_download.html",
        {
            "title": "EFP Desktop",
            "downloads": downloads,
            "mac": any(download["platform"] != platforms.DEFAULT for download in downloads),
            "signed_in": user is not None,
            "devices_path": DEVICES_PATH,
            "sign_in_path": f"{sign_in}?next={quote(DEVICES_PATH, safe='')}",
        },
    )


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


def _devices(request: Request, user, *, removed: bool = False) -> Response:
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
            "downloads": _downloads(),
            "releases_path": RELEASES_PATH if is_system_admin(user) else "",
        },
    )


@router.get(DEVICES_PATH, response_class=HTMLResponse)
def devices_page(request: Request):
    user, _ = _viewer(request)
    if user is None:
        # Apps installed before the download page had an address of its own
        # open this one for a newer build, and their users need not be
        # members: whoever is not signed in gets the download page, which
        # links to the sign-in.
        return _redirect(DOWNLOAD_PATH)
    _require_desktop()
    return _devices(request, user, removed=request.query_params.get("removed") == "1")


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


# --- the releases an administrator pulls ----------------------------------------------


def _release_admin(request: Request):
    """``(administrator, None)``, or ``(None, where to send the browser instead)``. Anyone else gets 404."""
    user, elsewhere = _viewer(request)
    if elsewhere is not None:
        return None, elsewhere
    if user is None:
        return None, _sign_in_first(RELEASES_PATH)
    if not is_system_admin(user):
        raise HTTPException(status_code=404, detail=N_("Not found"))
    return user, None


def _release_card(kind: str) -> dict:
    """One kind of release as the page shows it: what members get, where it came from, what GitHub has."""
    state = store.kept(kind)
    looked = pull.latest(kind)
    card = {
        "kind": kind,
        "repo": pull.repo_of(kind),
        "current": state.current,
        "previous": state.previous,
        "latest": looked.found,
        "latest_failed": looked.failed,
        "job": pull.job(kind),
        # What members get, for each platform: the app's version, or how many tools.
        "offered": [],
        "anything": False,
        "built_in": 0,
        "image": False,  # whether the image holds one of its own, to go back to
    }
    image = catalogue.tools_dir()
    pulled = store.current_dir(store.TOOLS)
    for platform in platforms.PLATFORMS:
        line = {"platform": platform, "label": platforms.label(platform), "version": "", "count": 0}
        if kind == store.APP:
            offered = app_release.current(platform)
            line["version"] = offered.version if offered is not None else ""
            card["image"] = card["image"] or (image is not None and app_release.read(image, platform) is not None)
        else:
            files = [found[0] for found in (catalogue.tool_file(spec.name, platform) for spec in catalogue.TOOL_SPECS) if found is not None]
            line["count"] = len(files)
            here = platforms.folder(pulled, platform) if pulled is not None else None
            card["built_in"] += sum(1 for path in files if path.parent != here)
        card["anything"] = card["anything"] or bool(line["version"] or line["count"])
        card["offered"].append(line)
    if kind == store.TOOLS:
        card["image"] = image is not None and catalogue.holds_tools(image)
    return card


def _releases(request: Request) -> Response:
    user, elsewhere = _release_admin(request)
    if elsewhere is not None:
        return elsewhere
    return _page(
        request,
        "desktop_releases.html",
        {
            "title": "EFP Desktop",
            "cards": [_release_card(kind) for kind in store.KINDS],
            "pull_action": f"{RELEASES_PATH}/pull",
            "back_action": f"{RELEASES_PATH}/back",
            "form_token": signin.releases_token(user.id),
            "username": display_name_of(user),
        },
    )


@router.get(RELEASES_PATH, response_class=HTMLResponse)
def releases_page(request: Request):
    return _releases(request)


def _change_release(request: Request, fields: dict[str, str], *, back: bool) -> Response:
    user, elsewhere = _release_admin(request)
    if elsewhere is not None:
        return elsewhere
    kind = fields.get("kind") or ""
    if kind in store.KINDS and signin.releases_token_matches(fields.get("token"), user.id):
        running = pull.job(kind)
        if running is not None and running.state == pull.RUNNING:
            pass  # one change at a time: the page shows the pull that is running
        elif back:
            if store.go_back(kind):
                pull.dismiss(kind)  # what the last pull brought is no longer the one in use
                logger.info("desktop: administrator %s put the earlier release of the %s back in use", user.id, kind)
        elif pull.start(kind, str(user.username)):
            logger.info("desktop: administrator %s started a pull of the %s", user.id, kind)
    return _redirect(RELEASES_PATH, 303)


@router.post(f"{RELEASES_PATH}/pull", response_class=HTMLResponse)
async def pull_release(request: Request):
    """Fetch the latest release of the app or of the tools from GitHub. The page shows how it goes."""
    fields = await _form(request)
    return await run_in_threadpool(_change_release, request, fields, back=False)


@router.post(f"{RELEASES_PATH}/back", response_class=HTMLResponse)
async def use_earlier_release(request: Request):
    """Offer the release that was in use before this one again."""
    fields = await _form(request)
    return await run_in_threadpool(_change_release, request, fields, back=True)
