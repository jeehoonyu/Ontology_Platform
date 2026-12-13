"""Give agent tool configurations and agent runs their agent's project.

`agent_tool_configs` and `agent_tool_runs` named only an agent id. Every read reached them
through the agent, so the project was implied rather than recorded: a run's prompt and
answer belonged to whichever project held that agent id at the time it was read. Both
tables gain a nullable, indexed `project_id`, filled for existing rows from the agent each
one names. A row whose agent no longer exists keeps none and is reachable only by a
principal who holds every project.

Revision ID: 0069_agent_tool_project
Revises: 0068_vertex_template_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069_agent_tool_project"
down_revision = "0068_vertex_template_project"
branch_labels = None
depends_on = None

TABLES = ("agent_tool_configs", "agent_tool_runs")


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _index(table: str) -> str:
    return f"ix_{table}_project_id"


def upgrade() -> None:
    bind = op.get_bind()
    parent = "project_id" in _columns(bind, "agent_definitions")
    for table in TABLES:
        columns = _columns(bind, table)
        if not columns:
            continue  # no table to alter (the baseline creates it)
        if "project_id" not in columns:
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
        if _index(table) not in {index["name"] for index in sa.inspect(bind).get_indexes(table)}:
            op.create_index(_index(table), table, ["project_id"])
        if parent:
            op.execute(sa.text(
                f"UPDATE {table} SET project_id = (SELECT agent_definitions.project_id FROM agent_definitions "
                f"WHERE agent_definitions.id = {table}.agent_id) WHERE project_id IS NULL"
            ))


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        if "project_id" not in _columns(bind, table):
            continue
        if _index(table) in {index["name"] for index in sa.inspect(bind).get_indexes(table)}:
            op.drop_index(_index(table), table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("project_id")
