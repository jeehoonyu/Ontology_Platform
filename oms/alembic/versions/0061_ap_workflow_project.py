"""Give Autopilot workflows a project.

A workflow dependency graph had no project, and its routes held no principal: anyone with
`edit` listed every tenant's workflows, added steps to any of them and read any graph.
`ap_workflows` gains a nullable, indexed `project_id`; a workflow's steps reach it through
the workflow. Existing workflows keep none: they stay reachable only by a principal who
holds every project.

Revision ID: 0061_ap_workflow_project
Revises: 0060_reliability_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0061_ap_workflow_project"
down_revision = "0060_reliability_project"
branch_labels = None
depends_on = None

TABLES = ("ap_workflows",)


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
