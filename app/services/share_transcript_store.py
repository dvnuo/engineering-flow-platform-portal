"""The Portal's own copy of a shared session: the rows behind ``/share/{token}`` while the assistant is stopped.

``share_transcripts`` decides when a copy is written and when it is served;
this module only reads and writes the two tables. The copy holds what a
viewer gets (the projected transcript, the session's name and the raster
images shown inline) and is replaced whenever the session read from the
runtime differs from it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import logging
from typing import Any, Iterable, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.session_share import SessionShare, SessionShareFile, SessionShareTranscript

logger = logging.getLogger(__name__)

# One inline image, and all the images of one share. A screenshot is a few
# hundred kilobytes; an image over the limit is simply not kept, and the
# page shows its name instead while the assistant is stopped.
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_SHARE_IMAGE_BYTES = 40 * 1024 * 1024
# An unchanged copy has its ``synced_at`` moved forward at most this often,
# so a page left on auto-refresh is not a write per poll.
SYNC_TOUCH_SECONDS = 60


def _content_json(name: Optional[str], messages: list[Any]) -> str:
    return json.dumps({"name": name or None, "messages": messages}, ensure_ascii=False, sort_keys=True, default=str)


def save_transcript(db: Session, share_id: str, *, name: Optional[str], messages: Iterable[Any], now: Optional[datetime] = None) -> bool:
    """Make the stored copy equal to what was just read; True when it was written or replaced.

    A share revoked while its session was being read gets no copy.
    """

    moment = now or datetime.utcnow()
    items = list(messages)
    content = _content_json(name, items)
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    row = db.get(SessionShareTranscript, share_id)
    if row is not None and row.content_hash == content_hash:
        if moment - row.synced_at >= timedelta(seconds=SYNC_TOUCH_SECONDS):
            row.synced_at = moment
            db.commit()
        return False
    if db.get(SessionShare, share_id) is None:
        return False
    message_count = len(items)
    if row is None:
        db.add(SessionShareTranscript(share_id=share_id, content_hash=content_hash, content_json=content, message_count=message_count, synced_at=moment))
    else:
        row.content_hash = content_hash
        row.content_json = content
        row.message_count = message_count
        row.synced_at = moment
    try:
        db.commit()
    except IntegrityError:
        # Another read of the same share stored its copy first.
        db.rollback()
        return False
    return True


def load_transcript(db: Session, share_id: str) -> Optional[dict[str, Any]]:
    """``{"name", "messages", "synced_at"}`` of the stored copy, or None when there is none."""

    row = db.get(SessionShareTranscript, share_id)
    if row is None:
        return None
    try:
        content = json.loads(row.content_json)
    except (TypeError, ValueError):
        logger.warning("Stored transcript of share %s is not JSON", share_id)
        return None
    messages = content.get("messages") if isinstance(content, dict) else None
    name = content.get("name") if isinstance(content, dict) else None
    return {
        "name": name if isinstance(name, str) and name.strip() else None,
        "messages": messages if isinstance(messages, list) else [],
        "synced_at": row.synced_at,
    }


def has_transcript(db: Session, share_id: str) -> bool:
    return db.scalar(select(func.count()).select_from(SessionShareTranscript).where(SessionShareTranscript.share_id == share_id)) > 0


def drop_copy(db: Session, share_id: str, *, commit: bool = True) -> None:
    """Remove the stored transcript and images of a share (it was revoked, or its session is gone)."""

    db.execute(delete(SessionShareFile).where(SessionShareFile.share_id == share_id))
    db.execute(delete(SessionShareTranscript).where(SessionShareTranscript.share_id == share_id))
    if commit:
        db.commit()


# --- images ----------------------------------------------------------------------


def stored_file_ids(db: Session, share_id: str) -> set[str]:
    return set(db.scalars(select(SessionShareFile.file_id).where(SessionShareFile.share_id == share_id)).all())


def stored_file_bytes(db: Session, share_id: str) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(SessionShareFile.size_bytes), 0)).where(SessionShareFile.share_id == share_id)) or 0)


def load_file(db: Session, share_id: str, file_id: str) -> Optional[tuple[bytes, str]]:
    """``(bytes, content type)`` of a stored image, or None."""

    row = db.get(SessionShareFile, (share_id, file_id))
    if row is None:
        return None
    return bytes(row.content), str(row.content_type)


def save_file(db: Session, share_id: str, file_id: str, *, content_type: str, content: bytes) -> bool:
    """Keep one image of a share; False when it does not fit the limits or the share is gone."""

    size = len(content or b"")
    if not size or size > MAX_IMAGE_BYTES:
        return False
    if db.get(SessionShare, share_id) is None:
        return False
    if db.get(SessionShareFile, (share_id, file_id)) is not None:
        return True
    if stored_file_bytes(db, share_id) + size > MAX_SHARE_IMAGE_BYTES:
        return False
    db.add(SessionShareFile(share_id=share_id, file_id=file_id, content_type=str(content_type or "")[:100], size_bytes=size, content=content))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    return True


def prune_files(db: Session, share_id: str, keep: Iterable[str]) -> int:
    """Remove the stored images the transcript no longer shows; how many went."""

    wanted = set(keep)
    stale = [file_id for file_id in stored_file_ids(db, share_id) if file_id not in wanted]
    if not stale:
        return 0
    db.execute(delete(SessionShareFile).where(SessionShareFile.share_id == share_id, SessionShareFile.file_id.in_(stale)))
    db.commit()
    return len(stale)
