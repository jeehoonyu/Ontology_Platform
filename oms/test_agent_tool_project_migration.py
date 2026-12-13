"""Agent tool configurations and runs gain their agent's project (migration 0069).

`agent_tool_configs` and `agent_tool_runs` each gain a nullable, indexed `project_id`. A row
written before takes the project of the agent it names; one whose agent no longer exists
keeps none. The downgrade drops the indexes and the columns.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0068_vertex_template_project"
TABLES = ("agent_tool_configs", "agent_tool_runs")
SEED = [
    "INSERT INTO agent_definitions (id, project_id, display_name, allowed_object_types, allowed_actions, "
    "approval_required, created_at, updated_at) VALUES ('helper', 'plant', 'Helper', '[]', '[]', 1, 1, 1)",
    "INSERT INTO agent_tool_configs (agent_id, tools, retrieval, created_at, updated_at) "
    "VALUES ('helper', '[]', '{}', 1, 1)",
    "INSERT INTO agent_tool_configs (agent_id, tools, retrieval, created_at, updated_at) "
    "VALUES ('gone', '[]', '{}', 1, 1)",
    "INSERT INTO agent_tool_runs (id, agent_id, prompt, tool_calls, proposed_actions, retrieval, policy_summary, answer, created_at) "
    "VALUES ('r1', 'helper', 'p', '[]', '[]', '{}', '{}', 'a', 1)",
    "INSERT INTO agent_tool_runs (id, agent_id, prompt, tool_calls, proposed_actions, retrieval, policy_summary, answer, created_at) "
    "VALUES ('r2', 'gone', 'p', '[]', '[]', '{}', '{}', 'a', 1)",
]


def index(table):
    return f"ix_{table}_project_id"


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'agent-tool-project-migration.db')}"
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
        # A fresh chain may already build today's models; drop the column to stand for a
        # database that reached 0068 before these rows had projects.
        for table in TABLES:
            if index(table) in indexes(connection, table):
                connection.execute(text(f"DROP INDEX {index(table)}"))
            if "project_id" in columns(connection, table):
                connection.execute(text(f"ALTER TABLE {table} DROP COLUMN project_id"))
            assert "project_id" not in columns(connection, table), f"the prior head still has {table}.project_id"
        for statement in SEED:
            connection.execute(text(statement))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" in columns(connection, table), f"the upgrade did not add {table}.project_id"
            assert index(table) in indexes(connection, table), f"the upgrade did not index {table}"
        configs = dict(connection.execute(text("SELECT agent_id, project_id FROM agent_tool_configs")).all())
        assert configs == {"helper": "plant", "gone": None}, f"configurations took the wrong projects: {configs}"
        runs = dict(connection.execute(text("SELECT id, project_id FROM agent_tool_runs")).all())
        assert runs == {"r1": "plant", "r2": None}, f"runs took the wrong projects: {runs}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" not in columns(connection, table), f"the downgrade left {table}.project_id"
            assert index(table) not in indexes(connection, table), f"the downgrade left {table}'s index"
    engine.dispose()

print("Agent tool project migration verified: configurations and runs take their agent's project, orphans unassigned, downgrade clean.")
