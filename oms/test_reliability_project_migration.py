"""Reliability records gain a project (migration 0060).

`data_quality_contracts`, `data_quality_runs`, `lineage_impact_runs` and `backfill_plans` gain
a nullable, indexed `project_id`. A contract and its runs take the project of the asset they
check; a contract whose asset is gone, an impact run and a backfill plan keep none. The
downgrade drops the indexes and the columns.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0059_mcp_proposal_project"
TABLES = ("data_quality_contracts", "data_quality_runs", "lineage_impact_runs", "backfill_plans")
SEED = [
    "INSERT INTO data_assets (id, project_id, display_name, kind, asset_schema, records, created_at, updated_at) "
    "VALUES ('sensor', 'plant', 'Sensor', 'dataset', '{}', '[]', 1, 1)",
    "INSERT INTO data_quality_contracts (id, display_name, asset_id, checks, thresholds, enabled, created_at, updated_at) "
    "VALUES ('old', 'Old', 'sensor', '[]', '{}', 1, 1, 1)",
    "INSERT INTO data_quality_contracts (id, display_name, asset_id, checks, thresholds, enabled, created_at, updated_at) "
    "VALUES ('orphan', 'Orphan', 'gone', '[]', '{}', 1, 1, 1)",
    "INSERT INTO data_quality_runs (id, contract_id, asset_id, status, row_count, check_results, summary, created_at) "
    "VALUES ('old', 'old', 'sensor', 'PASS', 0, '[]', '{}', 1)",
    "INSERT INTO lineage_impact_runs (id, resource_kind, resource_id, direction, impacted_nodes, impacted_edges, summary, created_at) "
    "VALUES ('old', 'dataset', 'sensor', 'downstream', '[]', '[]', '{}', 1)",
    "INSERT INTO backfill_plans (id, display_name, pipeline_ids, asset_ids, parameters, status, run_results, created_at, updated_at) "
    "VALUES ('old', 'Old', '[]', '[]', '{}', 'DRAFT', '[]', 1, 1)",
]
EXPECTED = {
    ("data_quality_contracts", "old"): "plant",
    ("data_quality_contracts", "orphan"): None,
    ("data_quality_runs", "old"): "plant",
    ("lineage_impact_runs", "old"): None,
    ("backfill_plans", "old"): None,
}

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'reliability-project-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(__file__), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection, table):
        return {column["name"] for column in inspect(connection).get_columns(table)}

    def indexes(connection, table):
        return {row["name"] for row in inspect(connection).get_indexes(table)}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for table in TABLES:
            index = f"ix_{table}_project_id"
            # A fresh chain may already build today's models; drop the column to stand for a
            # database that reached 0059 before these rows had projects.
            if index in indexes(connection, table):
                connection.execute(text(f"DROP INDEX {index}"))
            if "project_id" in columns(connection, table):
                connection.execute(text(f"ALTER TABLE {table} DROP COLUMN project_id"))
            assert "project_id" not in columns(connection, table), f"the prior head still has {table}.project_id"
        for statement in SEED:
            connection.execute(text(statement))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" in columns(connection, table), f"the upgrade did not add {table}.project_id"
            assert f"ix_{table}_project_id" in indexes(connection, table), f"the upgrade did not index {table}"
        for (table, row_id), expected in EXPECTED.items():
            project = connection.execute(text(f"SELECT project_id FROM {table} WHERE id = :id"), {"id": row_id}).scalar_one()
            assert project == expected, f"{table} {row_id}: expected {expected}, got {project}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" not in columns(connection, table), f"the downgrade left {table}.project_id"
            assert f"ix_{table}_project_id" not in indexes(connection, table), f"the downgrade left {table}'s index"
        assert connection.execute(text("SELECT status FROM backfill_plans WHERE id = 'old'")).scalar_one() == "DRAFT"
    engine.dispose()

print("Reliability project migration verified: contracts and runs take their asset's project, the rest stay unassigned, and it downgrades.")
