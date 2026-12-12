"""Give data contracts, their runs, lineage impact runs and backfill plans a project.

The reliability routes held no principal: any caller who could `execute` listed, ran and
summarised every tenant's data contracts, read the rows of any asset through a contract, and
walked the whole lineage graph. Each of the four tables gains a nullable, indexed
`project_id`. A contract, and each of its runs, takes the project of the asset it checks; a
contract whose asset is gone keeps none. Impact runs and backfill plans keep none, and stay
reachable only by a principal who holds every project.

Revision ID: 0060_reliability_project
Revises: 0059_mcp_proposal_project
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0060_reliability_project"
down_revision = "0059_mcp_proposal_project"
branch_labels = None
depends_on = None

TABLES = ("data_quality_contracts", "data_quality_runs", "lineage_impact_runs", "backfill_plans")
FROM_ASSET = ("data_quality_contracts", "data_quality_runs")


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
    if "project_id" in _columns(bind, "data_assets"):
        for table in FROM_ASSET:
            if "asset_id" in _columns(bind, table):
                op.execute(sa.text(
                    f"UPDATE {table} SET project_id = "
                    f"(SELECT data_assets.project_id FROM data_assets WHERE data_assets.id = {table}.asset_id) "
                    f"WHERE project_id IS NULL"
                ))


def downgrade() -> None:
    bind = op.get_bind()
    for table in TABLES:
        if "project_id" not in _columns(bind, table):
            continue
        if _index(table) in {index["name"] for index in sa.inspect(bind).get_indexes(table)}:
            op.drop_index(_index(table), table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_column("project_id")
