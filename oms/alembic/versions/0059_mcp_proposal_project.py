"""Give MCP proposals the project they would write.

A staged MCP mutation had no project: any administrator listed every tenant's staged
arguments and could commit any of them. `mcp_proposals` gains a nullable, indexed
`project_id`, the project the mutation would write. Existing proposals keep none: they stay
reachable only by a principal who holds every project.

Revision ID: 0059_mcp_proposal_project
Revises: 0058_thread_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0059_mcp_proposal_project"
down_revision = "0058_thread_project"
branch_labels = None
depends_on = None

TABLES = ("mcp_proposals",)


def _index(table: str) -> str:
    return f"ix_{table}_project_id"


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        columns = _columns(bind, table)
        if not columns:
            continue  # no table to alter (the baseline creates it)
        if "project_id" not in columns:
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
        if _index(table) not in {index["name"] for index in sa.inspect(bind).get_indexes(table)}:
            op.create_index(_index(table), table, ["project_id"])


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        if "project_id" not in _columns(bind, table):
            continue
        if _index(table) in {index["name"] for index in sa.inspect(bind).get_indexes(table)}:
            op.drop_index(_index(table), table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("project_id")
