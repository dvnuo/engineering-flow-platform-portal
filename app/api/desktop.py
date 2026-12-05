"""What the desktop app calls (docs/DESKTOP_CONTRACT.md).

``POST /api/desktop/token`` ends a sign-in that the member approved in their
browser (app/desktop_pages.py); every other address takes the token that
made, as ``Authorization: Bearer``, and nothing else: no cookie signs a
desktop app in. A token whose member lost their access to the Portal is
answered 401 like one that never existed, and the app then signs itself out.

Everything that needs a sign-in answers 404 while the deployment has no tools
for the desktop app (``EFP_DESKTOP_TOOLS_DIR``), and 426 to an app older than
the deployment still answers (``EFP_DESKTOP_MINIMUM_VERSION``).

``GET /api/desktop/release`` and the program it names need no sign-in: an app
that can no longer sign in must still be able to find the build that can.

An app that is not a Windows one says so with ``?platform=`` on the addresses
that hand out files (app/services/desktop/platforms.py); a platform the Portal
does not know is answered 404.

Beside the member's own settings a signed-in app reads three things of the
Portal's: the instructions and skills of an assistant type
(``/kits/{id}``), and two lists it shows with links into the Portal, the
member's apps (``/apps``) and tasks (``/tasks``). It still changes nothing:
an app is opened, and a task is followed, in the member's browser.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.i18n import N_
from app.models.desktop_token import DesktopToken
from app.models.user import User
from app.repositories.agent_task_repo import AgentTaskRepository
from app.repositories.assistant_type_repo import AssistantTypeRepository
from app.services.apps import settings as apps_settings
from app.services.apps.access import app_enabled, display_name_of, is_member_active
from app.services.apps.app_service import AppService
from app.services.desktop import catalogue, kits, platforms, release as app_release, signin, tokens
from app.services.desktop.profile import build_profile
from app.services.locale_service import locale_from_accept_language, resolve_locale_for_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/desktop", tags=["desktop"])

NO_STORE = {"Cache-Control": "no-store"}
TOO_OLD = N_("This version of EFP Desktop is too old for this Portal. Get the new one from the Portal's account menu, under EFP Desktop computers, then sign in again.")
TOKEN_REQUEST_MAX_BYTES = 16 * 1024
# The Portal's own pages for what the desktop app only lists.
APPS_PAGE = "/app#/apps"
TASKS_PAGE = "/app#/tasks"
LIST_MAX = 100


def _require_desktop(request: Request) -> None:
    if not catalogue.desktop_enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    if app_release.too_old(request.headers.get("user-agent")):
        raise HTTPException(status_code=status.HTTP_426_UPGRADE_REQUIRED, detail=TOO_OLD)


def asked_platform(request: Request) -> str:
    """The platform of the app that asks: Windows when it does not say, 404 for one the Portal does not know."""
    found = platforms.parse(request.query_params.get("platform"))
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    return found


@dataclass
class DesktopCaller:
    user: User
    token: DesktopToken


def desktop_caller(request: Request, db: Session = Depends(get_db)) -> DesktopCaller:
    """The signed-in desktop app behind a request, or 401."""
    _require_desktop(request)
    scheme, _, presented = (request.headers.get("authorization") or "").partition(" ")
    row = tokens.find(db, presented.strip()) if scheme.lower() == "bearer" else None
    user = db.get(User, row.user_id) if row is not None else None
    if row is None or user is None or not is_member_active(db, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=N_("Unauthorized"),
            headers={"WWW-Authenticate": "Bearer"},
        )
    tokens.note_use(db, row)
    return DesktopCaller(user=user, token=row)


@router.post("/token")
async def issue_token(request: Request, db: Session = Depends(get_db)):
    """Trade an approval's code and the app's verifier for a token."""
    _require_desktop(request)
    body = await request.body()
    if len(body) > TOKEN_REQUEST_MAX_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=N_("Request too large"))
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        payload = {}

    refused = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=N_("This sign-in was not approved, or it took too long. Start it again from the desktop app."),
    )
    approval = signin.read_code(payload.get("code"))
    if approval is None or not signin.verifier_matches(payload.get("verifier"), approval.challenge):
        raise refused
    user = db.get(User, approval.user_id)
    if user is None or not is_member_active(db, user):
        raise refused
    value = tokens.issue(db, user.id, approval.grant_id, payload.get("name"))
    if value is None:
        # The code made a token already. Whoever holds that one keeps it; a
        # second is not made.
        logger.warning("desktop: a sign-in code was presented twice user_id=%s", user.id)
        raise refused
    logger.info("desktop: member %s signed a computer in", user.id)
    return JSONResponse(
        {"token": value, "user": {"username": str(user.username), "name": display_name_of(user)}},
        headers=NO_STORE,
    )


@router.delete("/token", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The app signs itself out: its token stops working."""
    tokens.revoke(db, caller.token)
    logger.info("desktop: member %s signed a computer out", caller.user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=NO_STORE)


@router.get("/profile")
def read_profile(request: Request, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The member's connectors, the tools' configuration for each, and the downloads.

    The titles are in the language the app asks for (``Accept-Language``,
    which it sets to its own), else the member's on the Portal.
    """
    platform = asked_platform(request)
    locale = locale_from_accept_language(request.headers.get("accept-language"))
    if not locale:
        locale = resolve_locale_for_user(caller.user, None).ui_locale
    return JSONResponse(build_profile(db, caller.user, locale, platform), headers=NO_STORE)


@router.get("/tools/{name}")
def download_tool(name: str, request: Request, caller: DesktopCaller = Depends(desktop_caller)):
    """One tool, as the profile listed it."""
    found = catalogue.tool_file(name, asked_platform(request))
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    path, _archive = found
    return FileResponse(path, media_type="application/octet-stream", filename=path.name, headers=NO_STORE)


def _when(value) -> str:
    """A stored time (UTC) as the app reads it."""
    return value.isoformat(timespec="seconds") + "Z" if value is not None else ""


def _names(header: str, etag: str) -> bool:
    """Whether an ``If-None-Match`` header names this content: any of its values, a weak one too, or ``*``."""
    for value in header.split(","):
        value = value.strip()
        if value == "*" or value.removeprefix("W/") == etag:
            return True
    return False


@router.get("/kits/{type_id}")
def download_kit(type_id: str, request: Request, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The instructions and skills of one assistant type, as a zip (app/services/desktop/kits.py).

    ``ETag`` names the content. An app that has it already says so with
    ``If-None-Match`` and is answered 304 without a body.
    """
    row = AssistantTypeRepository(db).get_by_id(type_id)
    if row is None or not row.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    found = row.id
    try:
        agents, skills = kits.parts_of(row)
        source = kits.source_for(db)
        # Making a kit may wait for GitHub: the request holds no database connection while it does.
        db.close()
        name, path = kits.archive(agents, skills, source)
    except kits.KitUnavailable as exc:
        logger.warning("desktop: no kit for assistant type %s: %s", found, exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    etag = f'"{name}"'
    headers = {"ETag": etag, **NO_STORE}
    if _names(request.headers.get("if-none-match") or "", etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(path, media_type="application/zip", filename=f"kit-{name}.zip", headers=headers)


@router.get("/apps")
def list_apps(caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The apps the member has and the ones shared with them, each with the address a browser opens.

    A list to look at: an app is opened in the browser, where the member's
    own session with the Portal decides what they may see.
    """
    if not apps_settings.apps_enabled():
        return JSONResponse({"enabled": False, "page": "", "apps": []}, headers=NO_STORE)
    user = caller.user
    service = AppService(db)
    mine = sorted(service.list_mine(user), key=lambda app: str(app.name or "").lower())
    shared = sorted(service.list_available(user), key=lambda app: str(app.name or "").lower())
    rows = []
    for app in (mine + shared)[:LIST_MAX]:
        own = app.owner_user_id == user.id
        owner = caller.user if own else db.get(User, app.owner_user_id)
        url = apps_settings.app_public_url(app.slug)
        rows.append(
            {
                "id": str(app.id),
                "name": str(app.name or ""),
                "description": str(app.description or ""),
                "owner": display_name_of(owner) if owner is not None else "",
                "mine": own,
                # Whether opening it leads anywhere: deployed, not switched off, and the host has an address.
                "ready": bool(url and app.current_release_id and app_enabled(db, app)[0] and app.desired_state != "stopped"),
                "url": url,
                "page": f"{APPS_PAGE}/{app.id}",
            }
        )
    return JSONResponse({"enabled": True, "page": APPS_PAGE, "apps": rows}, headers=NO_STORE)


@router.get("/tasks")
def list_tasks(caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The member's own tasks, newest first, each with its page on the Portal."""
    found = AgentTaskRepository(db).list_visible_to_user_summaries(user_id=caller.user.id, limit=LIST_MAX, owner="mine")
    rows = [
        {
            "id": str(task.get("id") or ""),
            "title": " ".join(str(task.get("title") or task.get("task_type") or "").split())[:200],
            "status": str(task.get("status") or ""),
            "assistant": str(task.get("assignee_agent_name") or ""),
            "created": _when(task.get("created_at")),
            "updated": _when(task.get("updated_at")),
            "page": f"{TASKS_PAGE}/{task.get('id')}",
        }
        for task in found
    ]
    return JSONResponse({"page": TASKS_PAGE, "tasks": rows}, headers=NO_STORE)


@router.get("/release")
def read_release(request: Request):
    """The build of the app itself that members update to, as its own build signed it. No sign-in."""
    found = app_release.current(asked_platform(request))
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    return JSONResponse(
        {
            "version": found.version,
            "size": found.size,
            "sha256": found.sha256,
            "signature": found.signature,
            "minimum": app_release.minimum_version(),
            "platform": found.platform,
            "url": f"/api/desktop/release/{found.path.name}",
        },
        headers=NO_STORE,
    )


@router.get("/release/{name}")
def download_release(name: str):
    """The file ``/release`` describes, by its name. No sign-in: this is also how a member gets the app the first time.

    Only the names of the app's own files are looked for, so no request can name a path.
    """
    found = app_release.by_file(name)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    return FileResponse(found.path, media_type="application/octet-stream", filename=found.path.name, headers=NO_STORE)
