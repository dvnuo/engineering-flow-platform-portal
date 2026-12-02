"""apps: whose model provider and connectors an app's calls run on

Revision ID: 20261201_0052
Revises: 20261130_0051
Create Date: 2026-12-01

An app's calls ran on its owner's settings and nothing else. An owner can now
choose, for the whole app, that they run on the settings of the member who is
using it:

- ``apps.connectors_from`` holds the choice, ``owner`` (every existing app) or
  ``visitor``;
- ``app_consents`` holds each member's permission for such an app to use
  their own model provider and connectors, with what they were shown when
  they gave it;
- ``app_executions.billed_user_id`` names the member whose settings a call
  ran on when that is not the owner; empty on every existing row, which
  means the owner.

Guarded like earlier revisions: what is already there is left alone.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261201_0052"
down_revision = "20261130_0051"
branch_labels = None
depends_on = None

APPS = "apps"
EXECUTIONS = "app_executions"
CONSENTS = "app_consents"
CONSENTS_USER_INDEX = "ix_app_consents_user_id"


def _inspector():
    return sa.inspect(op.get_bind())


def _tables() -> set[str]:
    return set(_inspector().get_table_names())


def _columns(table_name: str) -> set[str]:
    if table_name not in _tables():
        return set()
    return {column["name"] for column in _inspector().get_columns(table_name)}


def upgrade() -> None:
    columns = _columns(APPS)
    if columns and "connectors_from" not in columns:
        op.add_column(APPS, sa.Column("connectors_from", sa.String(length=16), nullable=False, server_default="owner"))

    columns = _columns(EXECUTIONS)
    if columns and "billed_user_id" not in columns:
        op.add_column(EXECUTIONS, sa.Column("billed_user_id", sa.Integer(), nullable=True))

    if CONSENTS not in _tables():
        op.create_table(
            CONSENTS,
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("app_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("owner_user_id", sa.Integer(), nullable=False),
            sa.Column("scope_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("app_id", "user_id", name="uq_app_consents_app_user"),
        )
        op.create_index(CONSENTS_USER_INDEX, CONSENTS, ["user_id"], unique=False)


def downgrade() -> None:
    if CONSENTS in _tables():
        op.drop_index(CONSENTS_USER_INDEX, table_name=CONSENTS)
        op.drop_table(CONSENTS)

    # Batch mode: SQLite rebuilds the table, the others alter it in place.
    if "billed_user_id" in _columns(EXECUTIONS):
        with op.batch_alter_table(EXECUTIONS) as batch_op:
            batch_op.drop_column("billed_user_id")

    if "connectors_from" in _columns(APPS):
        with op.batch_alter_table(APPS) as batch_op:
            batch_op.drop_column("connectors_from")
