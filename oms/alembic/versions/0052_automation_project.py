"""Give Automate automations a project.

`atm_automations` had no project, and neither had anything under it (conditions,
effects, execution settings, retry configs, runs, activity, dependencies), so any
caller with `execute` listed, read, rewired and ran every tenant's automations and
read their run history. The table gains a nullable, indexed `project_id`, and the
seven child tables reach it through their `automation_id`. Existing rows keep none,
as media sets did in 0048 and Notepad documents in 0051: they stay unassigned,
reachable only by a principal who holds every project, until someone assigns one
(`POST /automations/{id}/project`). New automations are created in a project.

Revision ID: 0052_automation_project
Revises: 0051_notepad_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0052_automation_project"
down_revision = "0051_notepad_project"
branch_labels = None
depends_on = None

TABLES = ("atm_automations",)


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
            continue  # no table to alter (0038's baseline creates it)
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
