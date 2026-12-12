"""Give Contour analyses their dataset's project.

A Contour analysis was scoped only by reading its dataset on every request; the row itself
named no project, so every list loaded every tenant's analyses before filtering. It gains a
nullable, indexed `project_id`, filled for existing rows from the dataset each one names.
A row whose dataset no longer exists keeps none and is reachable only by a principal who
holds every project.

Revision ID: 0064_contour_analysis_project
Revises: 0063_compute_module_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0064_contour_analysis_project"
down_revision = "0063_compute_module_project"
branch_labels = None
depends_on = None

TABLE = "contour_analyses"
INDEX = f"ix_{TABLE}_project_id"


def _columns(bind, table: str) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, TABLE)
    if not columns:
        return  # no table to alter (the baseline creates it)
    if "project_id" not in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
    if INDEX not in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["project_id"])
    if "project_id" in _columns(bind, "data_assets"):
        op.execute(sa.text(
            f"UPDATE {TABLE} SET project_id = (SELECT data_assets.project_id FROM data_assets "
            f"WHERE data_assets.id = {TABLE}.input_asset_id) WHERE project_id IS NULL"
        ))


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
