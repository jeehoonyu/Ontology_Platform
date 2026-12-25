"""Shared property types and reliability snapshots gain a project (migration 0077, C1).

Both tables gain a nullable, indexed `project_id`. A shared property type written before keeps
it empty, which means shared by every project, as every one was. The upgrade applies twice;
the downgrade drops the indexes and the columns.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text

PRIOR = "0076_agent_model_provider"
TABLES = ("shared_property_types", "reliability_snapshots")

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'spt-snapshot-project-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(os.path.abspath(__file__)), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection, table):
        inspector = inspect(connection)
        if not inspector.has_table(table):
            return None
        return {column["name"] for column in inspector.get_columns(table)}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # A fresh chain may build today's models; drop the column to stand for a database that
        # reached the prior head before these tables had a project. A table the chain does not
        # create is made as it stood, so that both are exercised.
        if columns(connection, "reliability_snapshots") is None:
            connection.execute(text("CREATE TABLE reliability_snapshots (id VARCHAR PRIMARY KEY, snapshot_type VARCHAR, "
                                    "status VARCHAR, metrics JSON, created_at INTEGER)"))
        for table in TABLES:
            index = f"ix_{table}_project_id"
            if index in {i["name"] for i in inspect(connection).get_indexes(table)}:
                connection.execute(text(f"DROP INDEX {index}"))
            if "project_id" in columns(connection, table):
                connection.execute(text(f"ALTER TABLE {table} DROP COLUMN project_id"))
            assert "project_id" not in columns(connection, table)
        connection.execute(text("INSERT INTO shared_property_types (id, display_name, base_type, description, constraints, created_at) "
                                "VALUES ('iso_code', 'ISO code', 'string', '', '{}', 1)"))
        connection.execute(text("INSERT INTO reliability_snapshots (id, snapshot_type, status, metrics, created_at) "
                                "VALUES ('snap-1', 'summary', 'PASS', '{}', 1)"))

    alembic("upgrade", "head")  # through 0077, which adds the columns
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" in columns(connection, table), f"the upgrade did not add {table}.project_id"
            assert f"ix_{table}_project_id" in {i["name"] for i in inspect(connection).get_indexes(table)}, \
                f"the index on {table} is missing"
        shared = connection.execute(text("SELECT project_id FROM shared_property_types WHERE id = 'iso_code'")).scalar()
        assert shared is None, f"an existing shared property type was given a project: {shared!r}"
        kept = connection.execute(text("SELECT status FROM reliability_snapshots WHERE id = 'snap-1'")).scalar()
        assert kept == "PASS", "an existing snapshot was lost"

    alembic("upgrade", "head")  # applied twice, as CI does
    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" not in columns(connection, table), f"the downgrade left {table}.project_id"
    engine.dispose()

print("Shared property type and snapshot project migration verified: existing rows stay shared, upgrade idempotent, downgrade clean.")
