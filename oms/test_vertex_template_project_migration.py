"""Vertex templates gain a project (migration 0068).

`vtx_templates` gains a nullable, indexed `project_id`. A template whose object types and link
types all live in one project takes it; one spanning projects, or naming none, keeps none. The
downgrade drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0067_vertex_graph_project"
TABLE = "vtx_templates"
INDEX = f"ix_{TABLE}_project_id"
TEMPLATE = ("INSERT INTO vtx_templates (id, display_name, object_params, scalar_params, search_arounds, created_at) "
            "VALUES ('{id}', '{id}', '{params}', '[]', '{arounds}', 1)")
SEED = [
    "INSERT INTO object_types (id, project_id, display_name, properties, created_at, updated_at) "
    "VALUES ('alpha_person', 'alpha', 'Person', '{}', 1, 1)",
    "INSERT INTO object_types (id, project_id, display_name, properties, created_at, updated_at) "
    "VALUES ('beta_person', 'beta', 'Person', '{}', 1, 1)",
    "INSERT INTO link_types (id, project_id, display_name, source_object_type_id, target_object_type_id, cardinality) "
    "VALUES ('beta_knows', 'beta', 'knows', 'beta_person', 'beta_person', 'MANY_TO_MANY')",
    TEMPLATE.format(id="alpha_tpl", params='[{"name": "root", "object_type_id": "alpha_person"}]', arounds='[]'),
    TEMPLATE.format(id="crossing", params='[{"name": "root", "object_type_id": "alpha_person"}]',
                    arounds='[{"link_type_id": "beta_knows"}]'),
    TEMPLATE.format(id="bare", params='[]', arounds='[{"direction": "both"}]'),
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'vertex-template-project-migration.db')}"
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
        # database that reached 0067 before templates had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        for statement in SEED:
            connection.execute(text(statement))
        assert "project_id" not in columns(connection), "the prior head still has vtx_templates.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add vtx_templates.project_id"
        assert INDEX in indexes(connection), "the upgrade did not index vtx_templates"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"alpha_tpl": "alpha", "crossing": None, "bare": None}, f"backfill took the wrong projects: {projects}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left vtx_templates.project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("Vertex template project migration verified: one-project templates placed, the rest unassigned, downgrade clean.")
