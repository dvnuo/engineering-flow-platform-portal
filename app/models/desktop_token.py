from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DesktopToken(Base):
    """One computer a member signed the desktop app in on (docs/DESKTOP_CONTRACT.md).

    The app holds the token; the Portal keeps its SHA-256 hash only, so a
    copy of this table signs nobody in. ``grant_id`` is the approval the
    token was issued for: unique, so the code an approval ends in can be
    traded for a token once and no more.
    """

    __tablename__ = "desktop_tokens"

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_desktop_tokens_token_hash"),
        UniqueConstraint("grant_id", name="uq_desktop_tokens_grant_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    grant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    device_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
