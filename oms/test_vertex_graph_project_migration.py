"""Vertex graphs gain a project (migration 0067).

`vtx_graphs` gains a nullable, indexed `project_id`. A graph whose objects and links all live
in one project takes it; one spanning projects, or holding nothing, keeps none. The downgrade
drops the index and the column.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0066_vertex_control_panel_project"
TABLE = "vtx_graphs"
INDEX = f"ix_{TABLE}_project_id"
GRAPH = ("INSERT INTO vtx_graphs (id, display_name, seed_object_ids, nodes, edges, layout_type, styles, created_at, "
         "updated_at) VALUES ('{id}', '{id}', '{seeds}', '{nodes}', '{edges}', 'auto', '{{}}', 1, 1)")
SEED = [
    "INSERT INTO object_instances (id, project_id, object_type_id, properties, lineage, created_at, updated_at) "
    "VALUES ('a1', 'alpha', 'person', '{}', '{}', 1, 1)",
    "INSERT INTO object_instances (id, project_id, object_type_id, properties, lineage, created_at, updated_at) "
    "VALUES ('a2', 'alpha', 'person', '{}', '{}', 1, 1)",
    "INSERT INTO object_instances (id, project_id, object_type_id, properties, lineage, created_at, updated_at) "
    "VALUES ('b1', 'beta', 'person', '{}', '{}', 1, 1)",
    "INSERT INTO link_instances (id, project_id, link_type_id, source_object_id, target_object_id, properties, created_at) "
    "VALUES ('lx', 'beta', 'knows', 'a2', 'b1', '{}', 1)",
    GRAPH.format(id="alpha_graph", seeds='["a1"]', nodes='[{"id": "a1"}, {"id": "a2"}]', edges='[]'),
    GRAPH.format(id="crossing", seeds='["a1"]', nodes='[{"id": "a1"}, {"id": "a2"}]', edges='[{"id": "lx"}]'),
    GRAPH.format(id="spanning", seeds='["a1", "b1"]', nodes='[]', edges='[]'),
    GRAPH.format(id="empty", seeds='[]', nodes='[]', edges='[]'),
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'vertex-graph-project-migration.db')}"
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
        # database that reached 0066 before graphs had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        for statement in SEED:
            connection.execute(text(statement))
        assert "project_id" not in columns(connection), "the prior head still has vtx_graphs.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add vtx_graphs.project_id"
        assert INDEX in indexes(connection), "the upgrade did not index vtx_graphs"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"alpha_graph": "alpha", "crossing": None, "spanning": None, "empty": None}, f"backfill took the wrong projects: {projects}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left vtx_graphs.project_id"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("Vertex graph project migration verified: one-project graphs placed, the rest unassigned, downgrade clean.")
