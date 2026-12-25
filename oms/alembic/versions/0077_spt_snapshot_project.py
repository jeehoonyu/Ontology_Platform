"""Give shared property types and reliability snapshots a project (C1 of PLAN_AIP_ROUND_2026-12-25).

They were the last two tables holding project work without recording a project
(GOAL_TENANCY T10). Both gain a nullable, indexed `project_id`. Existing shared property
types keep it empty, which means shared by every project, as before; one created with a
project belongs to that project alone, as interfaces since migration 0071. Existing
reliability snapshots keep it empty, which means a summary across the projects its caller
viewed.

Revision ID: 0077_spt_snapshot_project
Revises: 0076_agent_model_provider
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0077_spt_snapshot_project"
down_revision = "0076_agent_model_provider"
branch_labels = None
depends_on = None

TABLES = ("shared_property_types", "reliability_snapshots")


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
            continue  # no table to alter (the baseline, or the module itself, creates it)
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
