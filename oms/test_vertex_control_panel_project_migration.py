"""Vertex control-panel settings gain a project (migration 0066).

`vtx_control_panel` gains a nullable, indexed `project_id`, and the instance-wide row that
existed before is filed under `default`. The downgrade drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0065_gis_display_project"
TABLE = "vtx_control_panel"
INDEX = f"ix_{TABLE}_project_id"
SEED = [
    "INSERT INTO vtx_control_panel (id, settings, updated_at) "
    "VALUES ('vtx_control_panel_singleton', '{\"theme\": \"dark\"}', 1)",
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'vertex-control-panel-migration.db')}"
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
        # database that reached 0065 before the control panel had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        for statement in SEED:
            connection.execute(text(statement))
        assert "project_id" not in columns(connection), "the prior head still has vtx_control_panel.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add vtx_control_panel.project_id"
        assert INDEX in indexes(connection), "the upgrade did not index vtx_control_panel"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"vtx_control_panel_singleton": "default"}, f"backfill took the wrong projects: {projects}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left vtx_control_panel.project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("Vertex control panel migration verified: the instance row is filed under default, downgrade clean.")
