"""Give DevOps products a project, and bound installs to the project they land in.

A product had none and no route named a caller, so anyone holding `deploy` listed every
tenant's products, added releases, inputs and outputs to them, installed them into any
project, and read, upgraded, locked and uninstalled every other tenant's installations.
`devops_products` gains a nullable, indexed `project_id` (the publishing project); releases,
requirements, ports and snapshots reach theirs through `product_id`, and an installation
already names its `target_project`. Existing products keep none: they stay reachable only by a
principal who holds every project until someone assigns one
(`POST /devops/products/{id}/project`).

Revision ID: 0057_product_project
Revises: 0056_content_source_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0057_product_project"
down_revision = "0056_content_source_project"
branch_labels = None
depends_on = None

TABLES = ("devops_products",)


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
