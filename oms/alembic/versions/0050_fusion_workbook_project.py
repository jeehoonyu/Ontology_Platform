"""Give Fusion workbooks a project.

`fus_workbooks` had no project, so any caller listed every tenant's workbooks and
read, wrote, evaluated and wrote back from every tenant's sheets. The table gains a
nullable, indexed `project_id`. Existing workbooks keep none, as media sets did in
0048: they stay unassigned, reachable only by a principal who holds every project,
until someone assigns one (`POST /fusion/workbooks/{id}/project`). New workbooks are
created in a project. Sheets, cells and references reach their project through their
workbook, so they gain no column.

Revision ID: 0050_fusion_workbook_project
Revises: 0049_principal_favorites
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0050_fusion_workbook_project"
down_revision = "0049_principal_favorites"
branch_labels = None
depends_on = None

TABLE = "fus_workbooks"
INDEX = "ix_fus_workbooks_project_id"


def _columns(bind) -> set:
    inspector = sa.inspect(bind)
    if not inspector.has_table(TABLE):
        return set()
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind)
    if not columns:
        return  # no fus_workbooks table to alter (0038's baseline creates it)
    if "project_id" not in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column("project_id", sa.String(), nullable=True))
    if INDEX not in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.create_index(INDEX, TABLE, ["project_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
