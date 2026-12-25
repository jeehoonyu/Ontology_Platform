"""Live webhooks get their settings and a delivery log (migration 0074, A3).

`wh_webhooks` gains `live` (not null, false for every existing row), `url` and `secret_ref`;
`wh_deliveries` is created. The upgrade applies twice; the downgrade drops the table and the
three columns and keeps the webhooks.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0073_submission_measured_metrics"
WEBHOOKS = "wh_webhooks"
DELIVERIES = "wh_deliveries"
COLUMNS = ("live", "url", "secret_ref")
SEED = (
    "INSERT INTO wh_webhooks (id, project_id, display_name, mode, request_config, input_parameters, "
    "output_parameters, mock_response, created_at, updated_at) "
    "VALUES ('kept', 'default', 'Kept', 'writeback', '{}', '[]', '[]', '{\"status\": 200}', 1, 1)"
)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'webhook-deliveries-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(os.path.abspath(__file__)), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def columns(connection, table):
        return {column["name"] for column in inspect(connection).get_columns(table)}

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 0001 builds today's models, so a fresh chain already has both. Remove them to stand for
        # a database that reached 0073 before live webhooks.
        if inspect(connection).has_table(DELIVERIES):
            connection.execute(text(f"DROP TABLE {DELIVERIES}"))
        for column in COLUMNS:
            if column in columns(connection, WEBHOOKS):
                connection.execute(text(f"ALTER TABLE {WEBHOOKS} DROP COLUMN {column}"))
        assert not inspect(connection).has_table(DELIVERIES), "the prior head still has wh_deliveries"
        connection.execute(text(SEED))

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert set(COLUMNS) <= columns(connection, WEBHOOKS), f"the upgrade did not add {COLUMNS}"
        row = connection.execute(text(f"SELECT live, url, secret_ref FROM {WEBHOOKS} WHERE id = 'kept'")).one()
        assert not row[0] and row[1] is None and row[2] is None, f"an existing webhook became live: {tuple(row)}"
        assert inspect(connection).has_table(DELIVERIES), "the upgrade did not create wh_deliveries"
        expected = {"id", "project_id", "webhook_id", "event_type", "source", "source_id", "payload", "status",
                    "attempts", "max_attempts", "next_attempt_at", "lease_expires_at", "last_status_code",
                    "last_error", "attempt_log", "created_at", "updated_at", "delivered_at"}
        assert columns(connection, DELIVERIES) == expected, f"wh_deliveries has {sorted(columns(connection, DELIVERIES))}"
        indexed = {tuple(index["column_names"]) for index in inspect(connection).get_indexes(DELIVERIES)}
        assert {("project_id",), ("status",), ("next_attempt_at",)} <= indexed, f"indexes: {indexed}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()
    with engine.begin() as connection:
        connection.execute(text(
            f"INSERT INTO {DELIVERIES} (id, project_id, webhook_id, event_type, source, payload, status, attempts, "
            "max_attempts, next_attempt_at, attempt_log, created_at, updated_at) "
            "VALUES ('d1', 'default', 'kept', 'webhook.ping', 'ping', '{}', 'pending', 0, 5, 1, '[]', 1, 1)"))

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert not inspect(connection).has_table(DELIVERIES), "the downgrade left wh_deliveries"
        for column in COLUMNS:
            assert column not in columns(connection, WEBHOOKS), f"the downgrade left {WEBHOOKS}.{column}"
        kept = connection.execute(text(f"SELECT display_name FROM {WEBHOOKS} WHERE id = 'kept'")).scalar_one()
        assert kept == "Kept", "the downgrade lost a webhook"
    engine.dispose()

print("Webhook deliveries migration verified: existing webhooks stay mocks, upgrade idempotent, downgrade clean.")
