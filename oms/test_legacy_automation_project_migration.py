"""Legacy automations gain the project their condition and effect name (migration 0070).

`automation_definitions` gains a nullable, indexed `project_id`. A row written before takes
the one project its referenced object type, action type, pipeline and logic function share,
`default` when it names none, and none when they disagree. The downgrade drops the index and
the column.
"""

import json
import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0069_agent_tool_project"
TABLE = "automation_definitions"
INDEX = "ix_automation_definitions_project_id"


def automation(automation_id, condition, effect):
    return (
        f"INSERT INTO {TABLE} (id, display_name, description, \"trigger\", condition, effect, enabled, "
        "created_at, updated_at) VALUES (:id, :id, '', '{}', :condition, :effect, 1, 1, 1)",
        {"id": automation_id, "condition": json.dumps(condition), "effect": json.dumps(effect)},
    )


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'legacy-automation-project-migration.db')}"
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
        # database that reached 0069 before automations had projects.
        if INDEX in indexes(connection):
            connection.execute(text(f"DROP INDEX {INDEX}"))
        if "project_id" in columns(connection):
            connection.execute(text(f"ALTER TABLE {TABLE} DROP COLUMN project_id"))
        assert "project_id" not in columns(connection), "the prior head still has the column"
        connection.execute(text(
            "INSERT INTO object_types (id, project_id, display_name, properties, created_at, updated_at) "
            "VALUES ('pump', 'plant', 'Pump', '{}', 1, 1)"))
        connection.execute(text(
            "INSERT INTO object_types (id, project_id, display_name, properties, created_at, updated_at) "
            "VALUES ('ledger', 'finance', 'Ledger', '{}', 1, 1)"))
        connection.execute(text(
            "INSERT INTO action_types (id, project_id, display_name, parameters, rules) "
            "VALUES ('close-books', 'finance', 'Close books', '{}', '{}')"))
        for statement, values in (
            automation("watch-pumps", {"type": "object_count", "object_type_id": "pump"}, {}),
            automation("names-nothing", {}, {}),
            # The condition names plant, the effect finance: it could never run.
            automation("names-both", {"type": "object_count", "object_type_id": "pump"},
                       {"action_type_id": "close-books"}),
            # A reference to nothing that exists is no project at all.
            automation("names-missing", {}, {"pipeline_id": "gone"}),
        ):
            connection.execute(text(statement), values)

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert "project_id" in columns(connection), "the upgrade did not add the column"
        assert INDEX in indexes(connection), "the upgrade did not index it"
        projects = dict(connection.execute(text(f"SELECT id, project_id FROM {TABLE}")).all())
        assert projects == {"watch-pumps": "plant", "names-nothing": "default", "names-both": None,
                            "names-missing": "default"}, (
            f"automations took the wrong projects: {projects}")
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert "project_id" not in columns(connection), "the downgrade left the column"
        assert INDEX not in indexes(connection), "the downgrade left the index"
    engine.dispose()

print("Legacy automation project migration verified: one named project taken, none -> default, "
      "disagreeing -> unassigned, downgrade clean.")
