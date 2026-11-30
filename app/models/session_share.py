from datetime import datetime
from typing import Optional
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class SessionShare(Base):
    """A read-only share of one chat session.

    The page at ``/share/{token}`` reads the session live from the runtime
    while the assistant runs, so the row only says who may open it:
    ``scope`` is ``members`` (any signed-in, allowlisted member) or
    ``anyone`` (whoever has the link, no sign-in). One share per session;
    revoking deletes the row. ``title`` is the session's name when it was
    shared, shown only while the assistant's pod is stopped and the runtime
    has not published a name. What the page shows while the pod is stopped
    is the copy in ``SessionShareTranscript``.
    """

    __tablename__ = "session_shares"
    __table_args__ = (
        UniqueConstraint("agent_id", "session_id", name="uq_session_shares_agent_session"),
        Index("ix_session_shares_owner_user_id", "owner_user_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="members")
    title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class SessionShareTranscript(Base):
    """The Portal's copy of a shared session, served while its assistant is not running.

    Not a snapshot of the moment the session was shared: the Portal rewrites
    it whenever it reads the session from the runtime and finds it changed
    (when the share is made, after every turn the runtime reports, on every
    live view and before the Portal stops the pod). A session only changes
    while its assistant runs, so the copy a stopped assistant leaves behind
    is the session as it is. ``content_json`` holds what viewers get, the
    projected transcript and the session's name, never the runtime's raw
    payload. ``synced_at`` is when the Portal last found the copy equal to
    the runtime's session. The row goes with its share.
    """

    __tablename__ = "session_share_transcripts"

    share_id: Mapped[str] = mapped_column(ForeignKey("session_shares.id"), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    content_json: Mapped[str] = mapped_column(Text, nullable=False)
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    synced_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class SessionShareFile(Base):
    """A raster image a shared session shows inline, kept so it still loads while the assistant is stopped.

    Only the images of the stored transcript, within the size limits of
    ``app/services/share_transcript_store.py``; one that the session no
    longer shows is removed with the next copy.
    """

    __tablename__ = "session_share_files"

    share_id: Mapped[str] = mapped_column(ForeignKey("session_shares.id"), primary_key=True)
    file_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
