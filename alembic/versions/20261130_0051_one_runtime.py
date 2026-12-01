"""one runtime: the engine choice leaves assistants and assistant types

Revision ID: 20261130_0051
Revises: 20261129_0050
Create Date: 2026-11-30

The Portal used to run an assistant on one of two runtimes and stored which
one in ``agents.runtime_type`` (and, for the presets of simple mode, in
``assistant_types.runtime_type``). There is one runtime now, so both columns
go, with the index on the first.

An assistant that was on the other runtime (``opencode``) is moved onto this
one: its image becomes the deployment's default image
(``DEFAULT_AGENT_IMAGE_REPO`` / ``DEFAULT_AGENT_IMAGE_TAG``, read when the
revision runs). Its pod keeps the old image until the assistant is next
started or restarted, and the sessions the other runtime kept in its own
format are not carried over.

``agent_executions``, ``error_events`` and ``usage_daily_rollups`` keep their
``runtime_type`` column for the rows that carry it; nothing writes an engine
there or reads the column any more.

Guarded like earlier revisions: a column that is already gone is left alone.
The downgrade brings the columns back with every row on ``native``; it does
not put a moved assistant back on its old image.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261130_0051"
down_revision = "20261129_0050"
branch_labels = None
depends_on = None

AGENTS = "agents"
ASSISTANT_TYPES = "assistant_types"
COLUMN = "runtime_type"
AGENTS_INDEX = "ix_agents_runtime_type"
RETIRED_RUNTIME = "opencode"


def _inspector():
    return sa.inspect(op.get_bind())


def _has_column(table_name: str, column_name: str = COLUMN) -> bool:
    inspector = _inspector()
    if table_name not in inspector.get_table_names():
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def _has_index(table_name: str, index_name: str) -> bool:
    return any(index.get("name") == index_name for index in _inspector().get_indexes(table_name))


def _default_image() -> str:
    """The image a new assistant gets, as app/api/agents.py builds it; "" when the deployment names no repository."""
    from app.config import get_settings

    settings = get_settings()
    repo = (settings.default_agent_image_repo or "").strip()
    tag = (settings.default_agent_image_tag or "latest").strip() or "latest"
    return f"{repo}:{tag}" if repo else ""


def _move_retired_assistants() -> None:
    image = _default_image()
    if not image:
        return
    agents = sa.table(AGENTS, sa.column("image", sa.String), sa.column(COLUMN, sa.String))
    op.get_bind().execute(
        agents.update().where(sa.func.lower(agents.c.runtime_type) == RETIRED_RUNTIME).values(image=image)
    )


def upgrade() -> None:
    if _has_column(AGENTS):
        _move_retired_assistants()
        had_index = _has_index(AGENTS, AGENTS_INDEX)
        # Batch mode: SQLite rebuilds the table, the others alter it in place.
        with op.batch_alter_table(AGENTS) as batch_op:
            if had_index:
                batch_op.drop_index(AGENTS_INDEX)
            batch_op.drop_column(COLUMN)

    if _has_column(ASSISTANT_TYPES):
        with op.batch_alter_table(ASSISTANT_TYPES) as batch_op:
            batch_op.drop_column(COLUMN)


def downgrade() -> None:
    if ASSISTANT_TYPES in _inspector().get_table_names() and not _has_column(ASSISTANT_TYPES):
        with op.batch_alter_table(ASSISTANT_TYPES) as batch_op:
            batch_op.add_column(sa.Column(COLUMN, sa.String(length=32), nullable=False, server_default="native"))

    if AGENTS in _inspector().get_table_names() and not _has_column(AGENTS):
        # The column had no server default (revision 0018): it is added with
        # one so the existing rows get a value, then the default is dropped.
        with op.batch_alter_table(AGENTS) as batch_op:
            batch_op.add_column(sa.Column(COLUMN, sa.String(length=32), nullable=False, server_default="native"))
        with op.batch_alter_table(AGENTS) as batch_op:
            batch_op.alter_column(
                COLUMN,
                existing_type=sa.String(length=32),
                existing_nullable=False,
                server_default=None,
            )
            batch_op.create_index(AGENTS_INDEX, [COLUMN])
