"""Give the developer toolchain's repositories, workspaces, code workbooks and
compute modules a project.

None of them had one, so any caller with `edit` listed, read, committed to and
merged every tenant's repositories, ran every code workbook and started every
compute module. Each of the four root tables gains a nullable, indexed
`project_id`; branches, files, commits, branch protection and pull requests
reach theirs through `repository_id`, workbook runs through `workbook_id` and
functions through `module_id`. Existing rows keep none, as automations did in
0052: they stay unassigned, reachable only by a principal who holds every
project, until someone assigns one (`POST .../{id}/project`). New rows are
created in a project.

Revision ID: 0053_dev_toolchain_project
Revises: 0052_automation_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0053_dev_toolchain_project"
down_revision = "0052_automation_project"
branch_labels = None
depends_on = None

TABLES = ("code_repositories", "code_workspaces", "code_workbooks", "devtools_compute_modules")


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
