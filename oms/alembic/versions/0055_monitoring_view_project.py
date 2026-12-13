"""Give monitoring views a project.

A monitoring view had none, and nothing about it named a caller: anyone with `edit` could
list every tenant's views, and a check could name any tenant's dataset or pipeline so that
evaluating the view reported its row count, missing columns, staleness and last build.
`monitoring_views` gains a nullable, indexed `project_id`. Existing views keep none: they
stay reachable only by a principal who holds every project until someone assigns one
(`POST /observability/monitoring-views/{id}/project`). New views are created in a project
and read only that project's datasets and pipelines.

Revision ID: 0055_monitoring_view_project
Revises: 0054_slate_carbon_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0055_monitoring_view_project"
down_revision = "0054_slate_carbon_project"
branch_labels = None
depends_on = None

TABLES = ("monitoring_views",)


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
