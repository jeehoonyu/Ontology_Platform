"""Give ontology interfaces an optional project (decision D2 of PLAN_MIDTERM_2026-12-24).

Interfaces were the one ontology resource every project shared, so a package could not carry
its own and one project's contract was every project's. The table gains a nullable, indexed
`project_id`. Existing rows keep it empty, which means shared by every project, as before;
an interface created with a project belongs to that project alone.

Revision ID: 0071_interface_project
Revises: 0070_legacy_automation_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0071_interface_project"
down_revision = "0070_legacy_automation_project"
branch_labels = None
depends_on = None

TABLE = "ontology_interfaces"
INDEX = "ix_ontology_interfaces_project_id"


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


def downgrade() -> None:
    bind = op.get_bind()
    if "project_id" not in _columns(bind, TABLE):
        return
    if INDEX in {index["name"] for index in sa.inspect(bind).get_indexes(TABLE)}:
        op.drop_index(INDEX, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("project_id")
