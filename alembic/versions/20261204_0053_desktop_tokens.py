"""desktop app: the computers a member signed it in on

Revision ID: 20261204_0053
Revises: 20261201_0052
Create Date: 2026-12-04

The desktop app signs in to the Portal as a member and reads that member's
connector settings, to run the connectors' tools on the member's own
computer. ``desktop_tokens`` holds one row per sign-in: whose it is, the
SHA-256 hash of the token the app holds, the approval it was issued for
(``grant_id``, unique, so one approval makes one token), the computer's name
as the app reported it, and when it was made and last used.

Guarded like earlier revisions: what is already there is left alone.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261204_0053"
down_revision = "20261201_0052"
branch_labels = None
depends_on = None

TOKENS = "desktop_tokens"
TOKENS_USER_INDEX = "ix_desktop_tokens_user_id"


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if TOKENS in _tables():
        return
    op.create_table(
        TOKENS,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("grant_id", sa.String(length=64), nullable=False),
        sa.Column("device_name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_desktop_tokens_token_hash"),
        sa.UniqueConstraint("grant_id", name="uq_desktop_tokens_grant_id"),
    )
    op.create_index(TOKENS_USER_INDEX, TOKENS, ["user_id"], unique=False)


def downgrade() -> None:
    if TOKENS in _tables():
        op.drop_index(TOKENS_USER_INDEX, table_name=TOKENS)
        op.drop_table(TOKENS)
