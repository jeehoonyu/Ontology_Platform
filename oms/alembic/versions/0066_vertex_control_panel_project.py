"""Give Vertex control-panel settings a project.

The control panel was one row for the whole instance, so an editor in any project rewrote
every tenant's Vertex settings. `vtx_control_panel` gains a nullable, indexed `project_id`,
and the existing instance row is filed under the `default` project, whose members now read
and change it; every other project starts with its own empty settings.

Revision ID: 0066_vertex_control_panel_project
Revises: 0065_gis_display_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0066_vertex_control_panel_project"
down_revision = "0065_gis_display_project"
branch_labels = None
depends_on = None

TABLE = "vtx_control_panel"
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
    op.execute(sa.text(f"UPDATE {TABLE} SET project_id = 'default' WHERE project_id IS NULL"))


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
