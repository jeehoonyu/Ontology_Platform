"""Give GIS displays a project.

A display on a map layer was scoped by looking its layer up on every request, and one on any
other layer id belonged to no project, so every caller listed and read it. `gis_displays`
gains a nullable, indexed `project_id`, filled for existing rows from the map layer each one
names. A display on a layer id that names no map layer keeps none and is reachable only by a
principal who holds every project until it is assigned.

Revision ID: 0065_gis_display_project
Revises: 0064_contour_analysis_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0065_gis_display_project"
down_revision = "0064_contour_analysis_project"
branch_labels = None
depends_on = None

TABLE = "gis_displays"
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
    if "project_id" in _columns(bind, "map_layer_definitions"):
        op.execute(sa.text(
            f"UPDATE {TABLE} SET project_id = (SELECT map_layer_definitions.project_id FROM map_layer_definitions "
            f"WHERE map_layer_definitions.id = {TABLE}.layer_id) WHERE project_id IS NULL"
        ))


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
