"""Conversations shared from EFP Desktop: the copy the app sends, checked and kept.

A conversation in the desktop app lives on the member's computer, so a share
of one is a copy the app sends (``PUT /api/desktop/shares/{session_key}``)
and sends again to bring it up to date. ``/share/{token}`` shows it like a
shared session (app/share_pages.py), to the audience the member picked:

- ``group``: signed-in members of the owner's group (the rule a public
  assistant follows, app/services/work_visibility.py), system administrators
  and the owner;
- ``members``: every signed-in, allowlisted member;
- ``anyone``: whoever has the link, without signing in. Only while the Portal
  allows that audience for shared sessions (``SESSION_SHARE_ANYONE_ENABLED``);
  once it does not, such a link serves as ``members``.

The app sends the transcript in the shape that page renders (the projection
in app/services/session_share_service.py) and the raster images it shows
inline, each named by the SHA-256 of its content. Nothing of it is taken as
it comes: every message is rebuilt here from the fields the page uses, text
is bounded, and an image is kept only when its bytes are a raster image whose
hash is its name.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.i18n import N_
from app.models.desktop_share import DesktopShare, DesktopShareFile
from app.repositories.session_share_repo import new_share_token
from app.services.session_share_service import anyone_scope_enabled
from app.services.work_visibility import in_same_group, is_admin

MAX_MESSAGES = 2000
MAX_MARKDOWN_CHARS = 200_000
MAX_TITLE_CHARS = 255
MAX_ASSISTANT_NAME_CHARS = 120
MAX_MODEL_CHARS = 120
MAX_ATTACHMENTS = 20
MAX_ATTACHMENT_NAME_CHARS = 255
MAX_IMAGES = 40
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES_BYTES = 20 * 1024 * 1024

SCOPE_GROUP = "group"
SCOPE_MEMBERS = "members"
SCOPE_ANYONE = "anyone"
SCOPES = (SCOPE_GROUP, SCOPE_MEMBERS, SCOPE_ANYONE)

# \Z, not $: $ lets a key end in a newline.
SESSION_KEY = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:-]{0,199}\Z")
FILE_ID = re.compile(r"\A[0-9a-f]{64}\Z")


class CopyRefused(ValueError):
    """The copy cannot be kept; the message is a catalogue key, shown to the member by the app."""


def read_scope(value: Any) -> str:
    """The audience asked for; ``CopyRefused`` for one there is not, or ``anyone`` while the Portal allows no such link."""

    scope = str(value or "").strip().lower() or SCOPE_GROUP
    if scope not in SCOPES:
        raise CopyRefused(N_("Choose who can open the link: your group, the Portal's members, or anyone."))
    if scope == SCOPE_ANYONE and not anyone_scope_enabled():
        raise CopyRefused(N_("Sharing with anyone is turned off on this Portal"))
    return scope


def effective_scope(share: DesktopShare) -> str:
    """The audience the page enforces: an ``anyone`` link serves as ``members`` once the Portal turns that audience off."""

    scope = str(getattr(share, "scope", "") or SCOPE_GROUP)
    if scope not in SCOPES:
        return SCOPE_GROUP
    if scope == SCOPE_ANYONE and not anyone_scope_enabled():
        return SCOPE_MEMBERS
    return scope


def viewer_may_open(db: Session, share: DesktopShare, user: Any) -> bool:
    """``user`` is the signed-in, allowlisted member looking (None for a visitor)."""

    scope = effective_scope(share)
    if scope == SCOPE_ANYONE:
        return True
    if user is None:
        return False
    if scope == SCOPE_MEMBERS or is_admin(user) or getattr(user, "id", None) == share.owner_user_id:
        return True
    return in_same_group(db, share.owner_user_id, user)


def body_limit() -> int:
    """The most a copy may weigh as sent: the Portal's upload limit, which the ingress is set to let through."""

    return max(1, int(get_settings().max_upload_mb or 0)) * 1024 * 1024


def image_type(data: bytes) -> Optional[str]:
    """The type of a raster image by its first bytes; None for anything else (SVG included)."""

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None


@dataclass
class SharedCopy:
    title: Optional[str]
    assistant_name: str
    messages: list[dict[str, Any]]
    images: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # file_id -> (content type, content)


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    # A lone surrogate ("\ud83d" in the JSON; only a hand-made body has one)
    # cannot be stored as UTF-8: it becomes "?".
    return value[:limit].encode("utf-8", "replace").decode("utf-8")


def _line(value: Any, limit: int) -> str:
    return " ".join(_text(value, 4 * limit).split())[:limit]


def _timestamp(value: Any) -> str:
    """ISO 8601 text for when a message was written: the app sends milliseconds since the epoch."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _read_images(raw: Any) -> dict[str, tuple[str, bytes]]:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise CopyRefused(N_("The shared conversation could not be read."))
    if len(raw) > MAX_IMAGES:
        raise CopyRefused(N_("The shared conversation has too many images."))
    images: dict[str, tuple[str, bytes]] = {}
    total = 0
    for item in raw:
        if not isinstance(item, Mapping):
            raise CopyRefused(N_("The shared conversation could not be read."))
        file_id = str(item.get("file_id") or "").strip().lower()
        if not FILE_ID.match(file_id):
            raise CopyRefused(N_("The shared conversation could not be read."))
        try:
            content = base64.b64decode(str(item.get("data") or ""), validate=True)
        except (binascii.Error, ValueError):
            raise CopyRefused(N_("The shared conversation could not be read.")) from None
        if hashlib.sha256(content).hexdigest() != file_id:
            raise CopyRefused(N_("The shared conversation could not be read."))
        if len(content) > MAX_IMAGE_BYTES:
            raise CopyRefused(N_("An image in the shared conversation is too large."))
        kind = image_type(content)
        if kind is None:
            raise CopyRefused(N_("Only PNG, JPEG, GIF, WebP and BMP images can be shared."))
        total += len(content)
        if total > MAX_IMAGES_BYTES:
            raise CopyRefused(N_("The images in the shared conversation are too large together."))
        images[file_id] = (kind, content)
    return images


def _attachments(raw: Any, images: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    items = []
    for attachment in raw[:MAX_ATTACHMENTS]:
        if not isinstance(attachment, Mapping):
            continue
        name = _line(attachment.get("name"), MAX_ATTACHMENT_NAME_CHARS)
        file_id = str(attachment.get("file_id") or "").strip().lower()
        if file_id in images:
            items.append({"file_id": file_id, "name": name or "image", "content_type": images[file_id][0], "type": "image"})
        elif name:
            items.append({"file_id": "", "name": name, "content_type": "", "type": "file"})
    return items


def read_copy(payload: Any, *, owner_name: str) -> SharedCopy:
    """The copy the app sent, rebuilt from what the share page uses; ``CopyRefused`` when it cannot be kept."""

    if not isinstance(payload, Mapping) or not isinstance(payload.get("messages"), list):
        raise CopyRefused(N_("The shared conversation could not be read."))
    raw_messages = payload["messages"]
    if len(raw_messages) > MAX_MESSAGES:
        raise CopyRefused(N_("The conversation is too long to share."))
    images = _read_images(payload.get("images"))
    assistant_name = _line(payload.get("assistant_name"), MAX_ASSISTANT_NAME_CHARS) or "Assistant"
    title = _line(payload.get("title"), MAX_TITLE_CHARS) or None

    messages: list[dict[str, Any]] = []
    for raw in raw_messages:
        if not isinstance(raw, Mapping):
            continue
        role = str(raw.get("role") or "").lower()
        if role not in ("user", "assistant"):
            continue
        markdown = _text(raw.get("markdown"), MAX_MARKDOWN_CHARS)
        attachments = _attachments(raw.get("attachments"), images) if role == "user" else []
        if not markdown.strip() and not attachments:
            continue
        messages.append(
            {
                "id": f"m-{len(messages) + 1}",
                "role": role,
                "kind": "tool" if role == "assistant" and raw.get("kind") == "tool" else "message",
                "author": owner_name if role == "user" else assistant_name,
                "timestamp": _timestamp(raw.get("timestamp")),
                "markdown": markdown,
                "display_blocks": [],
                "attachments": attachments,
                "model": _line(raw.get("model"), MAX_MODEL_CHARS) if role == "assistant" else "",
            }
        )
    # Only the images some message shows are kept.
    shown = {a["file_id"] for m in messages for a in m["attachments"] if a["type"] == "image"}
    return SharedCopy(title=title, assistant_name=assistant_name, messages=messages, images={k: v for k, v in images.items() if k in shown})


# --- kept ----------------------------------------------------------------------------------


def find(db: Session, owner_user_id: int, session_key: str) -> Optional[DesktopShare]:
    return db.scalars(
        select(DesktopShare).where(DesktopShare.owner_user_id == owner_user_id, DesktopShare.session_key == session_key)
    ).first()


def find_by_token(db: Session, token: str) -> Optional[DesktopShare]:
    value = str(token or "").strip()
    if not value:
        return None
    return db.scalars(select(DesktopShare).where(DesktopShare.token == value)).first()


def save(db: Session, owner_user_id: int, session_key: str, copy: SharedCopy, scope: str) -> tuple[DesktopShare, bool]:
    """Keep the copy for ``scope``, replacing the one sent before; ``(share, created)``. The link stays the same."""

    try:
        return _save(db, owner_user_id, session_key, copy, scope)
    except IntegrityError:
        # Another request kept this conversation, or one of its images, at the
        # same moment: this copy, the later one, replaces it.
        db.rollback()
        return _save(db, owner_user_id, session_key, copy, scope)


def _save(db: Session, owner_user_id: int, session_key: str, copy: SharedCopy, scope: str) -> tuple[DesktopShare, bool]:
    now = datetime.utcnow()
    content = json.dumps({"messages": copy.messages}, ensure_ascii=False, separators=(",", ":"))
    share = find(db, owner_user_id, session_key)
    created = share is None
    if share is None:
        share = DesktopShare(token=new_share_token(), owner_user_id=owner_user_id, session_key=session_key, created_at=now)
        db.add(share)
    share.scope = scope
    share.title = copy.title
    share.assistant_name = copy.assistant_name
    share.content_json = content
    share.message_count = len(copy.messages)
    share.updated_at = now
    db.flush()

    kept = set(db.scalars(select(DesktopShareFile.file_id).where(DesktopShareFile.share_id == share.id)).all())
    for file_id in kept - set(copy.images):
        db.query(DesktopShareFile).filter(DesktopShareFile.share_id == share.id, DesktopShareFile.file_id == file_id).delete()
    for file_id, (content_type, data) in copy.images.items():
        if file_id in kept:
            continue
        db.add(DesktopShareFile(share_id=share.id, file_id=file_id, content_type=content_type, size_bytes=len(data), content=data, created_at=now))
    db.commit()
    db.refresh(share)
    return share, created


def set_scope(db: Session, share: DesktopShare, scope: str) -> DesktopShare:
    """Change who may open the link and nothing else."""

    share.scope = scope
    db.commit()
    db.refresh(share)
    return share


def delete(db: Session, share: DesktopShare) -> None:
    db.query(DesktopShareFile).filter(DesktopShareFile.share_id == share.id).delete()
    db.delete(share)
    db.commit()


def messages_of(share: DesktopShare) -> list[dict[str, Any]]:
    try:
        content = json.loads(share.content_json or "{}")
    except ValueError:
        return []
    messages = content.get("messages") if isinstance(content, dict) else None
    return messages if isinstance(messages, list) else []


def load_file(db: Session, share: DesktopShare, file_id: str) -> Optional[tuple[bytes, str]]:
    row = db.get(DesktopShareFile, (share.id, str(file_id or "")))
    if row is None:
        return None
    return bytes(row.content), row.content_type
