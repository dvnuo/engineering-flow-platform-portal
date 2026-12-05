from datetime import datetime
from typing import Optional
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DesktopShare(Base):
    """A read-only copy of a conversation a member shared from EFP Desktop (docs/DESKTOP_CONTRACT.md).

    The conversation lives on the member's computer, so the Portal cannot read
    it the way it reads an assistant's session: the app sends the copy itself,
    and sending it again replaces it. ``/share/{token}`` shows it to whom
    ``scope`` says: ``group`` (signed-in members of the owner's group),
    ``members`` (any signed-in, allowlisted member) or ``anyone`` (whoever has
    the link, while the Portal allows that audience at all).
    ``session_key`` is the conversation's id in the app, one share per member
    and conversation. ``content_json`` holds what viewers get, already in the
    shape of a shared session's transcript (``{"messages": [...]}``).
    ``updated_at`` is when the copy was last sent.
    """

    __tablename__ = "desktop_shares"
    __table_args__ = (UniqueConstraint("owner_user_id", "session_key", name="uq_desktop_shares_owner_session"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    session_key: Mapped[str] = mapped_column(String(200), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="group")
    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    assistant_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class DesktopShareFile(Base):
    """A raster image the shared copy shows inline, sent with it by the app.

    ``file_id`` is the SHA-256 of the content, so a copy sent again keeps an
    image it already had. Images the copy no longer shows are removed when it
    is replaced; all of them go with the share.
    """

    __tablename__ = "desktop_share_files"

    share_id: Mapped[str] = mapped_column(ForeignKey("desktop_shares.id"), primary_key=True)
    file_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
