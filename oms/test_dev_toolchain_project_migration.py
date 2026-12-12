"""Dev-toolchain roots gain a project; existing ones keep none (migration 0053).

As automations did in 0052, code repositories, code workspaces, code workbooks and
dev-toolchain compute modules each gain a nullable, indexed `project_id`, and a row
created before it stays unassigned (NULL) until someone assigns it. The downgrade
drops the indexes and the columns.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from tier_b_evidence import current_head

PRIOR = "0052_automation_project"
TABLES = ("code_repositories", "code_workspaces", "code_workbooks", "devtools_compute_modules")
INSERTS = {
    "code_repositories": "INSERT INTO code_repositories (id, display_name, language, template, default_branch, "
                         "created_at, updated_at) VALUES ('old', 'Old repository', 'python', 'transforms', "
                         "'master', 100, 100)",
    "code_workspaces": "INSERT INTO code_workspaces (id, display_name, kind, status, packages, created_at, "
                       "updated_at) VALUES ('old', 'Old workspace', 'vscode', 'running', '[]', 100, 100)",
    "code_workbooks": "INSERT INTO code_workbooks (id, display_name, language, environment, nodes, created_at, "
                      "updated_at) VALUES ('old', 'Old workbook', 'python', '{}', '[]', 100, 100)",
    "devtools_compute_modules": "INSERT INTO devtools_compute_modules (id, display_name, namespace, language, "
                                "status, replicas, created_at, updated_at) VALUES ('old', 'Old module', "
                                "'default', 'python', 'Stopped', 0, 100, 100)",
}

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'dev-toolchain-project-migration.db')}"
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
        for table in TABLES:
            index = f"ix_{table}_project_id"
            # A fresh chain may already build today's models; drop the column to stand for a
            # database that reached 0052 before these rows had projects.
            if index in indexes(connection, table):
                connection.execute(text(f"DROP INDEX {index}"))
            if "project_id" in columns(connection, table):
                connection.execute(text(f"ALTER TABLE {table} DROP COLUMN project_id"))
            connection.execute(text(INSERTS[table]))
            assert "project_id" not in columns(connection, table), f"the prior head still has {table}.project_id"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" in columns(connection, table), f"the upgrade did not add {table}.project_id"
            assert f"ix_{table}_project_id" in indexes(connection, table), f"the upgrade did not index {table}"
            project = connection.execute(text(f"SELECT project_id FROM {table} WHERE id = 'old'")).scalar_one()
            assert project is None, f"an existing {table} row was filed under a project: {project}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        for table in TABLES:
            assert "project_id" not in columns(connection, table), f"the downgrade left {table}.project_id"
            assert f"ix_{table}_project_id" not in indexes(connection, table), f"the downgrade left {table}'s index"
        assert connection.execute(text("SELECT display_name FROM code_repositories WHERE id = 'old'")).scalar_one() == "Old repository"
    engine.dispose()

print("Dev-toolchain project migration verified: existing repositories, workspaces, workbooks and modules stay unassigned, and it downgrades.")
