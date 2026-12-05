"""desktop app: read-only copies of conversations shared from it

Revision ID: 20261205_0054
Revises: 20261204_0053
Create Date: 2026-12-05

A conversation in EFP Desktop lives on the member's computer, so sharing it
sends the Portal a copy, which ``/share/{token}`` shows to whom the member
chose.
``desktop_shares`` holds one row per member and conversation: the link's
token, whose it is, the conversation's id in the app (``session_key``), who
may open the link (``scope``: ``group``, ``members`` or ``anyone``), its
title and assistant's name, the transcript as viewers get it, and when the
copy was made and last sent. ``desktop_share_files`` holds the raster images
the copy shows inline, by the SHA-256 of their content.

Guarded like earlier revisions: what is already there is left alone.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261205_0054"
down_revision = "20261204_0053"
branch_labels = None
depends_on = None

SHARES = "desktop_shares"
FILES = "desktop_share_files"
TOKEN_INDEX = "ix_desktop_shares_token"
OWNER_INDEX = "ix_desktop_shares_owner_user_id"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if SHARES not in tables:
        op.create_table(
            SHARES,
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("token", sa.String(length=64), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("session_key", sa.String(length=200), nullable=False),
            sa.Column("scope", sa.String(length=16), nullable=False, server_default="group"),
            sa.Column("title", sa.String(length=255), nullable=True),
            sa.Column("assistant_name", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("content_json", sa.Text(), nullable=False),
            sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("owner_user_id", "session_key", name="uq_desktop_shares_owner_session"),
        )
        op.create_index(TOKEN_INDEX, SHARES, ["token"], unique=True)
        op.create_index(OWNER_INDEX, SHARES, ["owner_user_id"], unique=False)
    if FILES not in tables:
        op.create_table(
            FILES,
            sa.Column("share_id", sa.String(length=36), sa.ForeignKey("desktop_shares.id"), primary_key=True),
            sa.Column("file_id", sa.String(length=64), primary_key=True),
            sa.Column("content_type", sa.String(length=100), nullable=False),
            sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("content", sa.LargeBinary(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    tables = _tables()
    if FILES in tables:
        op.drop_table(FILES)
    if SHARES in tables:
        op.drop_index(OWNER_INDEX, table_name=SHARES)
        op.drop_index(TOKEN_INDEX, table_name=SHARES)
        op.drop_table(SHARES)
