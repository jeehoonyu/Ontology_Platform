"""GIS displays gain a project (migration 0065).

`gis_displays` gains a nullable, indexed `project_id`. A display made before it takes the
project of the map layer it names; one on a layer id that names no map layer keeps none. The
downgrade drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0064_contour_analysis_project"
TABLE = "gis_displays"
INDEX = f"ix_{TABLE}_project_id"
SEED = [
    "INSERT INTO map_layer_definitions (id, project_id, display_name, object_type_id, geometry_field, filters, style, "
    "visible, owner, created_at, updated_at) VALUES ('sites', 'plant', 'Sites', 'site', 'geometry', '{}', '{}', 1, 'system', 1, 1)",
    "INSERT INTO gis_displays (id, layer_id, name, symbol, style_rules, created_at) "
    "VALUES ('old', 'sites', 'Old', 'circle', '{}', 1)",
    "INSERT INTO gis_displays (id, layer_id, name, symbol, style_rules, created_at) "
    "VALUES ('orphan', 'sketch', 'Orphan', 'circle', '{}', 1)",
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'gis-display-project-migration.db')}"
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
        # database that reached 0064 before displays had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        for statement in SEED:
            connection.execute(text(statement))
        assert "project_id" not in columns(connection), "the prior head still has gis_displays.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add gis_displays.project_id"
        assert INDEX in indexes(connection), "the upgrade did not index gis_displays"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"old": "plant", "orphan": None}, f"backfill took the wrong projects: {projects}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left gis_displays.project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("GIS display project migration verified: backfill from the map layer, others unassigned, downgrade clean.")
