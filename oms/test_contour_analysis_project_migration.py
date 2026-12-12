"""Contour analyses gain their dataset's project (migration 0064).

`contour_analyses` gains a nullable, indexed `project_id`. An analysis built before it takes
the project of the dataset it names; one whose dataset no longer exists keeps none. The
downgrade drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0063_compute_module_project"
TABLE = "contour_analyses"
INDEX = f"ix_{TABLE}_project_id"
SEED = [
    "INSERT INTO data_assets (id, project_id, display_name, kind, asset_schema, records, created_at, updated_at) "
    "VALUES ('rates', 'plant', 'Rates', 'dataset', '{}', '[]', 1, 1)",
    "INSERT INTO contour_analyses (id, display_name, input_asset_id, boards, created_at, updated_at) "
    "VALUES ('old', 'Old', 'rates', '[]', 1, 1)",
    "INSERT INTO contour_analyses (id, display_name, input_asset_id, boards, created_at, updated_at) "
    "VALUES ('orphan', 'Orphan', 'gone', '[]', 1, 1)",
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'contour-project-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(__file__), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection):
        return {column["name"] for column in inspect(connection).get_columns(TABLE)}

    def indexes(connection):
        return {row["name"] for row in inspect(connection).get_indexes(TABLE)}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # A fresh chain may already build today's models; drop the column to stand for a
        # database that reached 0063 before analyses had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        for statement in SEED:
            connection.execute(text(statement))
        assert "project_id" not in columns(connection), "the prior head still has contour_analyses.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add contour_analyses.project_id"
        assert INDEX in indexes(connection), "the upgrade did not index contour_analyses"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"old": "plant", "orphan": None}, f"backfill took the wrong projects: {projects}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left contour_analyses.project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("Contour analysis project migration verified: backfill from the dataset, orphan unassigned, downgrade clean.")
