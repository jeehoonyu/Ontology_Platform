"""Fusion workbooks gain a project; the ones that already exist keep none (migration 0050).

As media sets did in 0048, `fus_workbooks` gains a nullable,
indexed `project_id`, and a workbook created before it stays unassigned (NULL) until someone
assigns it, rather than being filed under a default project. The downgrade drops the
index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0049_principal_favorites"
INDEX = "ix_fus_workbooks_project_id"

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'fusion-workbook-project-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(__file__), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection):
        return {column["name"] for column in inspect(connection).get_columns("fus_workbooks")}

    def indexes(connection):
        return {row["name"] for row in inspect(connection).get_indexes("fus_workbooks")}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 0001 builds today's models, so a fresh chain may already have the column. Drop it to
        # stand for a database that reached 0049 before workbooks had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text("ALTER TABLE fus_workbooks DROP COLUMN project_id"))
        connection.execute(text(
            "INSERT INTO fus_workbooks (id, display_name, created_at, updated_at) VALUES ('old', 'Old book', 100, 100)"))
        assert "project_id" not in columns(connection), "the prior head still has the column"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add project_id"
        assert INDEX in indexes(connection), "the upgrade did not index project_id"
        project = connection.execute(text("SELECT project_id FROM fus_workbooks WHERE id = 'old'")).scalar_one()
        assert project is None, f"an existing workbook was filed under a project: {project}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
        assert connection.execute(text("SELECT display_name FROM fus_workbooks WHERE id = 'old'")).scalar_one() == "Old book"
    engine.dispose()

print("Fusion workbook project migration verified: existing workbooks stay unassigned, and it downgrades.")
