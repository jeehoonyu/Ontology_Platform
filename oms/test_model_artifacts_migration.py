"""Model submissions gain `model_kind`, `model_artifact`, `model_endpoint` and `secret_ref`
(migration 0075, plan A4).

A row written before predicted with the stand-in, so it is marked "stand_in" with no artifact,
endpoint or secret reference. The upgrade applies twice; the downgrade drops all four columns.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0073_submission_measured_metrics"
TABLE = "model_submissions"
COLUMNS = ("model_kind", "model_artifact", "model_endpoint", "secret_ref")
SEED = [
    "INSERT INTO modeling_objectives (id, project_id, display_name, problem_type, target_field, feature_fields, "
    "created_at, updated_at) VALUES ('o1', 'default', 'O', 'regression', 'y', '[]', 1, 1)",
    "INSERT INTO model_submissions (id, project_id, objective_id, algorithm, metrics, metrics_source, released, "
    "status, created_at) VALUES ('s1', 'default', 'o1', 'regression', '{\"mae\": 0.2}', 'placeholder', 0, 'success', 1)",
]

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'model-artifacts-migration.db')}"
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
        # database that reached the prior head before submissions recorded their model.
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
        row = connection.execute(text(
            f"SELECT model_kind, model_artifact, model_endpoint, secret_ref FROM {TABLE} WHERE id = 's1'")).one()
        assert tuple(row) == ("stand_in", None, None, None), f"an existing submission was not marked stand_in: {tuple(row)}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for column in COLUMNS:
            assert column not in columns(connection), f"the downgrade left {TABLE}.{column}"
        row = connection.execute(text(f"SELECT metrics_source FROM {TABLE} WHERE id = 's1'")).one()
        assert tuple(row) == ("placeholder",), "the downgrade kept the row"
    engine.dispose()

print("Model artifacts migration verified: existing rows marked stand_in, upgrade idempotent, downgrade clean.")
