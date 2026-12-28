"""Recorded model exchanges get their table (migration 0078, N1).

`model_recordings` is created with its indexed project, provider, set and request hash. The
upgrade applies twice; the downgrade drops the table and keeps the providers.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0077_spt_snapshot_project"
TABLE = "model_recordings"
SEED = (
    "INSERT INTO model_gateway_providers (id, project_id, display_name, provider_type, allowed_models, policy, "
    "configuration, status, created_at, updated_at) "
    "VALUES ('kept', 'default', 'Kept', 'deterministic', '[]', '{}', '{}', 'ACTIVE', 1, 1)"
)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'model-recordings-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(os.path.abspath(__file__)) or ".", env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 0001 builds today's models, so a fresh chain already has the table. Remove it to stand
        # for a database that reached 0077 before recordings.
        if inspect(connection).has_table(TABLE):
            connection.execute(text(f"DROP TABLE {TABLE}"))
        assert not inspect(connection).has_table(TABLE), "the prior head still has model_recordings"
        connection.execute(text(SEED))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        inspector = inspect(connection)
        assert inspector.has_table(TABLE), "the upgrade did not create model_recordings"
        columns = {column["name"] for column in inspector.get_columns(TABLE)}
        expected = {"id", "project_id", "provider_id", "recording_set", "kind", "model_name", "request_hash",
                    "request", "response", "created_at"}
        assert expected <= columns, f"model_recordings lacks {sorted(expected - columns)}"
        indexed = {tuple(index["column_names"]) for index in inspector.get_indexes(TABLE)}
        for column in ("project_id", "provider_id", "recording_set", "request_hash"):
            assert (column,) in indexed, f"model_recordings.{column} is not indexed: {indexed}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert not inspect(connection).has_table(TABLE), "the downgrade left model_recordings"
        kept = connection.execute(text("SELECT id FROM model_gateway_providers")).scalars().all()
        assert kept == ["kept"], f"the downgrade touched the providers: {kept}"
    engine.dispose()

print("Model recordings migration verified: table and indexes created, upgrade idempotent, downgrade clean.")
