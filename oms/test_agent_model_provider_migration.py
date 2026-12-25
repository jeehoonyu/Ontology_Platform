"""Agent tool configurations gain `model_provider_id` and `model_name` (migration 0076, plan A1).

A configuration written before names no provider, so both are NULL and the agent keeps its
keyword selection. The upgrade applies twice; the downgrade drops both columns and keeps the row.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0075_model_artifacts"
TABLE = "agent_tool_configs"
COLUMNS = ("model_provider_id", "model_name")
SEED = [
    "INSERT INTO agent_tool_configs (agent_id, project_id, tools, retrieval, created_at, updated_at) "
    "VALUES ('a1', 'default', '[]', '{}', 1, 1)",
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'agent-model-provider-migration.db')}"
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
        # A fresh chain may already build today's models; drop the columns to stand for a
        # database that reached the prior head before agents named a model.
        for column in COLUMNS:
            if column in columns(connection):
                connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN {column}"))
            assert column not in columns(connection), f"the prior head still has {TABLE}.{column}"
        for statement in SEED:
            connection.execute(text(statement))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        for column in COLUMNS:
            assert column in columns(connection), f"the upgrade did not add {TABLE}.{column}"
        row = connection.execute(text(f"SELECT model_provider_id, model_name FROM {TABLE} WHERE agent_id = 'a1'")).one()
        assert tuple(row) == (None, None), f"an existing configuration named a provider: {tuple(row)}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for column in COLUMNS:
            assert column not in columns(connection), f"the downgrade left {TABLE}.{column}"
        row = connection.execute(text(f"SELECT project_id FROM {TABLE} WHERE agent_id = 'a1'")).one()
        assert tuple(row) == ("default",), "the downgrade kept the row"
    engine.dispose()

print("Agent model provider migration verified: existing rows name no provider, upgrade idempotent, downgrade clean.")
