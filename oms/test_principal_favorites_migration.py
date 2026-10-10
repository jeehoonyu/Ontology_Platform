"""Each principal's favorites get their table (migration 0049).

GOAL_HOME H13a: `platform_favorites` holds one row per principal, kind and target, unique on the
three, in the order starred (the integer id). A database that reached 0048 before favorites gains
the table; the downgrade drops it and leaves the rest alone.
"""

import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from tier_b_evidence import current_head

PRIOR = "0048_media_set_project"
TABLE = "platform_favorites"

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'principal-favorites-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def alembic(*args):
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
            cwd=os.path.dirname(__file__), env=env, capture_output=True, text=True,
        )
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"

    def tables(connection):
        return set(inspect(connection).get_table_names())

    alembic("upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 0001 builds today's models, so a fresh chain already has the table. Drop it to stand for a
        # database that reached 0048 before favorites.
        if TABLE in tables(connection):
            connection.execute(text(f"DROP TABLE {TABLE}"))
        connection.execute(text(
            "INSERT INTO media_sets (id, display_name, media_type, created_at) VALUES ('kept', 'Kept set', 'image', 100)"))
        assert TABLE not in tables(connection), "the prior head still has platform_favorites"

    alembic("upgrade", "head")
    with engine.connect() as connection:
        assert TABLE in tables(connection), "the upgrade did not create platform_favorites"
        columns = {column["name"] for column in inspect(connection).get_columns(TABLE)}
        assert columns == {"id", "principal_id", "kind", "target_id"}, f"platform_favorites has {sorted(columns)}"
        unique = {tuple(entry["column_names"]) for entry in inspect(connection).get_unique_constraints(TABLE)}
        assert ("principal_id", "kind", "target_id") in unique, f"no unique constraint on the principal's one target: {unique}"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == current_head()
    with engine.begin() as connection:
        connection.execute(text(f"INSERT INTO {TABLE} (principal_id, kind, target_id) VALUES ('p', 'app', 'graph')"))
    try:
        with engine.begin() as connection:
            connection.execute(text(f"INSERT INTO {TABLE} (principal_id, kind, target_id) VALUES ('p', 'app', 'graph')"))
        duplicated = True
    except IntegrityError:
        duplicated = False
    assert not duplicated, "two rows for one principal's one target"

    # Applied twice, as CI does.
    alembic("upgrade", "head")

    alembic("downgrade", PRIOR)
    with engine.connect() as connection:
        assert TABLE not in tables(connection), "the downgrade left platform_favorites"
        assert connection.execute(text("SELECT display_name FROM media_sets WHERE id = 'kept'")).scalar_one() == "Kept set"
    engine.dispose()

print("Principal favorites migration verified: the table, unique on the principal's one target, and it downgrades.")
