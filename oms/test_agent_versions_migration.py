"""Agent versions and feedback get their tables, and runs their version (migration 0079, G1).

`agent_versions` and `agent_feedback` are created with their indexes and unique keys, and
`agent_tool_runs` gains a nullable `agent_version`; a run written before keeps its row with no
version. The upgrade applies twice; the downgrade drops both tables and the column and keeps runs.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0078_model_recordings"
TABLES = ("agent_versions", "agent_feedback")
SEED = (
    "INSERT INTO agent_tool_runs (id, agent_id, project_id, prompt, tool_calls, proposed_actions, retrieval, "
    "policy_summary, answer, created_at) VALUES ('kept-run', 'agent-1', 'default', 'hello', '[]', '[]', '{}', '{}', "
    "'answer', 1)"
)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'agent-versions-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(os.path.abspath(__file__)) or ".", env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def run_columns(connection):
        return {column["name"] for column in inspect(connection).get_columns("agent_tool_runs")}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 0001 builds today's models, so a fresh chain already has the tables and the column.
        # Remove them to stand for a database that reached 0078 before versions.
        for table in TABLES:
            if inspect(connection).has_table(table):
                connection.execute(text(f"DROP TABLE {table}"))
        if "agent_version" in run_columns(connection):
            connection.execute(text("ALTER TABLE agent_tool_runs DROP COLUMN agent_version"))
        assert not any(inspect(connection).has_table(table) for table in TABLES), "the prior head still has the tables"
        assert "agent_version" not in run_columns(connection), "the prior head still has agent_tool_runs.agent_version"
        connection.execute(text(SEED))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        inspector = inspect(connection)
        expected = {
            "agent_versions": {"id", "project_id", "agent_id", "version", "snapshot", "snapshot_hash", "note",
                               "created_by", "created_at", "released", "released_at", "released_by",
                               "release_eval_run_id", "release_sequence", "releases"},
            "agent_feedback": {"id", "project_id", "agent_id", "agent_run_id", "agent_version", "rating", "comment",
                               "created_by", "created_at", "updated_at"},
        }
        indexed_columns = {"agent_versions": ("project_id", "agent_id"),
                           "agent_feedback": ("project_id", "agent_id", "agent_run_id")}
        unique_keys = {"agent_versions": ("project_id", "agent_id", "version"), "agent_feedback": ("agent_run_id", "created_by")}
        for table in TABLES:
            assert inspector.has_table(table), f"the upgrade did not create {table}"
            columns = {column["name"] for column in inspector.get_columns(table)}
            assert expected[table] <= columns, f"{table} lacks {sorted(expected[table] - columns)}"
            indexed = {tuple(index["column_names"]) for index in inspector.get_indexes(table)}
            for column in indexed_columns[table]:
                assert (column,) in indexed, f"{table}.{column} is not indexed: {indexed}"
            uniques = {tuple(item["column_names"]) for item in inspector.get_unique_constraints(table)}
            assert unique_keys[table] in uniques, f"{table} lacks its unique key {unique_keys[table]}: {uniques}"
        assert "agent_version" in run_columns(connection), "the upgrade did not add agent_tool_runs.agent_version"
        kept = connection.execute(text("SELECT id, agent_version FROM agent_tool_runs")).all()
        assert [tuple(row) for row in kept] == [("kept-run", None)], f"the run written before changed: {kept}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert not any(inspect(connection).has_table(table) for table in TABLES), "the downgrade left a table"
        assert "agent_version" not in run_columns(connection), "the downgrade left agent_tool_runs.agent_version"
        kept = connection.execute(text("SELECT id FROM agent_tool_runs")).scalars().all()
        assert kept == ["kept-run"], f"the downgrade touched the runs: {kept}"
    engine.dispose()

print("Agent versions migration verified: tables, indexes, unique keys and the run column created, "
      "upgrade idempotent, downgrade clean.")
