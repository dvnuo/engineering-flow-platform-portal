"""Sharing a conversation from EFP Desktop (docs/DESKTOP_CONTRACT.md §12).

The conversation is on the member's computer, so the app sends a copy:
``PUT /api/desktop/shares/{session_key}`` keeps it for the audience it names
(and replaces the one sent before, under the same link), ``PATCH`` changes
only the audience, ``GET`` says whether the conversation is shared, where and
with whom, ``DELETE`` takes the link away. ``session_key`` is the
conversation's id in the app. The page at the link is ``/share/{token}``, the
one shared sessions use; the audiences are in app/services/desktop/shares.py.

Like the rest of /api/desktop, these take the app's token and nothing else.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect

from app.api.desktop import NO_STORE, DesktopCaller, desktop_caller
from app.config import get_settings
from app.db import get_db
from app.i18n import N_
from app.repositories.audit_repo import AuditRepository
from app.services.apps.access import display_name_of
from app.services.desktop import shares
from app.services.group_service import GroupService
from app.services.session_share_service import anyone_scope_enabled, share_url

router = APIRouter(prefix="/api/desktop/shares", tags=["desktop"])


def _session_key(value: str) -> str:
    if not shares.SESSION_KEY.match(value or ""):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("Not found"))
    return value


def _audiences(db: Session, caller: DesktopCaller) -> dict:
    """What the app offers: the member's group by name, and whether a link for anyone may be made."""

    group = GroupService(db).find_group_of(caller.user)
    return {"group_name": str(getattr(group, "name", "") or ""), "anyone_enabled": anyone_scope_enabled()}


def _answer(request: Request, db: Session, caller: DesktopCaller, share) -> JSONResponse:
    origin = (get_settings().base_uri or str(request.base_url)).rstrip("/")
    return JSONResponse(
        {
            "shared": True,
            "url": share_url(origin, share.token),
            "scope": shares.effective_scope(share),
            "created_at": share.created_at.isoformat() + "Z",
            "updated_at": share.updated_at.isoformat() + "Z",
            "message_count": share.message_count,
            **_audiences(db, caller),
        },
        headers=NO_STORE,
    )


def _parse(body: bytes):
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


async def _json(request: Request, limit: int):
    return _parse(await _read_body(request, limit))


async def _read_body(request: Request, limit: int) -> bytes:
    too_large = HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail=N_("The conversation is too large to share."),
    )
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                raise too_large
        except ValueError:
            pass
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise too_large
            body += chunk
    except ClientDisconnect:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=N_("The shared conversation could not be read.")) from None
    return bytes(body)


@router.get("/{session_key}")
def read_share(session_key: str, request: Request, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """The share, or ``{"shared": false}`` with the audiences a new one may have."""
    share = shares.find(db, caller.user.id, _session_key(session_key))
    if share is None:
        return JSONResponse({"shared": False, **_audiences(db, caller)}, headers=NO_STORE)
    return _answer(request, db, caller, share)


@router.put("/{session_key}")
async def put_share(session_key: str, request: Request, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    key = _session_key(session_key)
    body = await _read_body(request, shares.body_limit())
    # Up to the upload limit of JSON and images to read, hash and store: not
    # on the event loop.
    share = await run_in_threadpool(_keep_copy, db, caller, key, body)
    return _answer(request, db, caller, share)


def _keep_copy(db: Session, caller: DesktopCaller, key: str, body: bytes):
    payload = _parse(body)
    try:
        scope = shares.read_scope(payload.get("scope") if isinstance(payload, dict) else None)
        copy = shares.read_copy(payload, owner_name=display_name_of(caller.user))
    except shares.CopyRefused as refused:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(refused)) from None
    share, created = shares.save(db, caller.user.id, key, copy, scope)
    AuditRepository(db).create(
        "share_desktop_session" if created else "update_desktop_session_share",
        "desktop_session",
        key,
        caller.user.id,
        {"scope": scope, "messages": share.message_count, "images": len(copy.images)},
    )
    return share


@router.patch("/{session_key}")
async def change_audience(session_key: str, request: Request, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    """Who may open the link, without sending the copy again: ``{"scope": ...}``."""
    key = _session_key(session_key)
    payload = await _json(request, 16 * 1024)
    share = shares.find(db, caller.user.id, key)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("This conversation is not shared"))
    try:
        scope = shares.read_scope(payload.get("scope") if isinstance(payload, dict) else None)
    except shares.CopyRefused as refused:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(refused)) from None
    if scope != share.scope:
        share = shares.set_scope(db, share, scope)
        AuditRepository(db).create("update_desktop_session_share", "desktop_session", key, caller.user.id, {"scope": scope})
    return _answer(request, db, caller, share)


@router.delete("/{session_key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_share(session_key: str, caller: DesktopCaller = Depends(desktop_caller), db: Session = Depends(get_db)):
    key = _session_key(session_key)
    share = shares.find(db, caller.user.id, key)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=N_("This conversation is not shared"))
    shares.delete(db, share)
    AuditRepository(db).create("unshare_desktop_session", "desktop_session", key, caller.user.id, {})
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=NO_STORE)
