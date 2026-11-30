"""session shares: the Portal's own copy of a shared session and its images

Revision ID: 20261129_0050
Revises: 20261122_0049
Create Date: 2026-11-29

A share page read the session from the assistant's pod on every load, so a
link stopped working the moment the assistant was stopped (by a member, or
by the idle worker after three days). The Portal now keeps a copy of what
the page shows and serves it while the pod is not running.

``session_share_transcripts`` holds, per share, the projected transcript
and the session's name as the Portal last read them from the runtime. It
is rewritten whenever a read finds the session changed, so it is not a
snapshot of the moment the session was shared. ``session_share_files``
holds the raster images that transcript shows inline. Both go with their
share. Shares that exist before this revision get their copy the next time
their assistant runs and the session is read.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261129_0050"
down_revision = "20261122_0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_share_transcripts",
        sa.Column("share_id", sa.String(length=36), sa.ForeignKey("session_shares.id"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("content_json", sa.Text(), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("share_id"),
    )
    op.create_table(
        "session_share_files",
        sa.Column("share_id", sa.String(length=36), sa.ForeignKey("session_shares.id"), nullable=False),
        sa.Column("file_id", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("share_id", "file_id"),
    )


def downgrade() -> None:
    op.drop_table("session_share_files")
    op.drop_table("session_share_transcripts")
