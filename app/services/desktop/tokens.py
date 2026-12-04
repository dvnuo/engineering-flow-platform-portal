"""Desktop sign-ins: one token per computer, ``efpd_`` and 43 url-safe characters.

The app sends the token as ``Authorization: Bearer`` with every call. The
Portal keeps its SHA-256 hash and nothing else, so the value exists on the
member's computer only. A sign-in ends when the member signs the app out,
when they remove the computer on the Portal's own page, when the account
loses its access to the Portal, or after ``IDLE_DAYS`` without a call.
Neither value is ever logged.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import hmac
import logging
import re
import secrets
from typing import Any, Optional

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.desktop_token import DesktopToken

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "efpd_"
TOKEN_RE = re.compile(r"^efpd_[A-Za-z0-9_-]{43}$")
# A computer that has not called for this long signs in again.
IDLE_DAYS = 30
# "Last used" is for the member's own list of computers: a note every few
# minutes is as much as that needs.
USE_NOTE_INTERVAL = timedelta(minutes=5)
DEVICE_NAME_MAX = 120
MAX_TOKENS_PER_MEMBER = 20


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def clean_device_name(value: Any) -> str:
    """A computer's name as the member will read it: printable, one line, not long."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(text.split())[:DEVICE_NAME_MAX]


def issue(db: Session, user_id: int, grant_id: str, device_name: Any, *, now: Optional[datetime] = None) -> Optional[str]:
    """A new token for ``user_id``; None when ``grant_id`` already made one.

    A member's oldest sign-ins make room once there are
    ``MAX_TOKENS_PER_MEMBER``, so the table cannot grow without end.
    """
    value = new_token()
    moment = now or datetime.utcnow()
    row = DesktopToken(
        user_id=user_id,
        token_hash=hash_token(value),
        grant_id=grant_id,
        device_name=clean_device_name(device_name),
        created_at=moment,
        last_used_at=moment,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    kept = list_for(db, user_id)
    for old in kept[MAX_TOKENS_PER_MEMBER:]:
        db.delete(old)
    if len(kept) > MAX_TOKENS_PER_MEMBER:
        db.commit()
    return value


def find(db: Session, value: Any, *, now: Optional[datetime] = None) -> Optional[DesktopToken]:
    """The sign-in a token stands for; None for anything else, an idle one included.

    The lookup is by hash, and the row's hash is compared in constant time,
    so neither comparison tells how close a guess was.
    """
    if not isinstance(value, str) or not TOKEN_RE.match(value):
        return None
    wanted = hash_token(value)
    row = db.scalar(select(DesktopToken).where(DesktopToken.token_hash == wanted))
    if row is None or not hmac.compare_digest(str(row.token_hash or ""), wanted):
        return None
    last = row.last_used_at or row.created_at
    if last is not None and (now or datetime.utcnow()) - last > timedelta(days=IDLE_DAYS):
        return None
    return row


def note_use(db: Session, row: DesktopToken, *, now: Optional[datetime] = None) -> bool:
    """Record that the sign-in was used, at most once per ``USE_NOTE_INTERVAL``."""
    moment = now or datetime.utcnow()
    if row.last_used_at is not None and moment - row.last_used_at < USE_NOTE_INTERVAL:
        return False
    try:
        db.execute(
            update(DesktopToken)
            .where(DesktopToken.id == row.id)
            .values(last_used_at=moment)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception:  # noqa: BLE001 - bookkeeping must never fail a call
        db.rollback()
        logger.warning("desktop: recording the last use of a sign-in failed token_id=%s", row.id, exc_info=True)
        return False
    return True


def list_for(db: Session, user_id: int) -> list[DesktopToken]:
    """A member's sign-ins, the most recently used first."""
    query = (
        select(DesktopToken)
        .where(DesktopToken.user_id == user_id)
        .order_by(DesktopToken.last_used_at.desc(), DesktopToken.id.desc())
    )
    return list(db.scalars(query).all())


def revoke(db: Session, row: DesktopToken) -> None:
    db.execute(delete(DesktopToken).where(DesktopToken.id == row.id))
    db.commit()


def revoke_by_id(db: Session, user_id: int, token_id: int) -> bool:
    """End one of ``user_id``'s sign-ins; False when it is not theirs or not there."""
    result = db.execute(delete(DesktopToken).where(DesktopToken.id == token_id, DesktopToken.user_id == user_id))
    db.commit()
    return bool(result.rowcount)
