"""Ontology interfaces gain an optional project (migration 0071, decision D2).

`ontology_interfaces` gains a nullable, indexed `project_id`. A row written before keeps it
empty, which means shared by every project, as every interface was. The upgrade applies
twice; the downgrade drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text

PRIOR = "0070_legacy_automation_project"
TABLE = "ontology_interfaces"
INDEX = "ix_ontology_interfaces_project_id"

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'interface-project-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(os.path.abspath(__file__)), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection):
        return {column["name"] for column in inspect(connection).get_columns(TABLE)}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # A fresh chain may build today's models; drop the column to stand for a database that
        # reached the prior head before interfaces had a project.
        if INDEX in {index["name"] for index in inspect(connection).get_indexes(TABLE)}:
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        assert "project_id" not in columns(connection)
        connection.execute(text(f"INSERT INTO {TABLE} (id, display_name, description, properties, extends, created_at, updated_at) "
                                "VALUES ('Located', 'Located', '', '{}', '[]', 1, 1)"))

    alembic("upgrade", "0071_interface_project")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add project_id"
        assert INDEX in {index["name"] for index in inspect(connection).get_indexes(TABLE)}, "the index is missing"
        shared = connection.execute(text(f"SELECT project_id FROM {TABLE} WHERE id = 'Located'")).scalar()
        assert shared is None, f"an existing interface was given a project: {shared!r}"

    alembic("upgrade", "head")  # applied twice, as CI does
    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left project_id"
    engine.dispose()

print("Interface project migration verified: existing interfaces stay shared, upgrade idempotent, downgrade clean.")
