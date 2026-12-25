"""`/system/migrations` reports the Alembic head, not a constant (R8 of GOAL_REPAIR_2026-08-23).

The route answered `current_version == expected_version == SCHEMA_VERSION` (32)
for every database, migrated or not. It now reads the head from the migration
scripts with Alembic's `ScriptDirectory` and the revision from the database's
`alembic_version` table, and says whether they agree. These check the three
states a database can be in, that the head is read rather than remembered, and
that the fields older callers read keep their type.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmpdir.name, 'system-migrations.db').as_posix()}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import system_hardening  # noqa: E402
from app.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.pilot_evidence import current_migration_head  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


client = TestClient(app)


def read():
    response = client.get("/system/migrations")
    check(response.status_code == 200, "the route answers", response.text[:300])
    return response.json()


# Two independent readers of the same chain must agree: Alembic's, and the
# text reader `/health/ready` already used. Neither is a literal in this file.
head = current_migration_head()

# --- a schema built by create_all, never stamped -----------------------------

body = read()
alembic = body["alembic"]
check(alembic["source"] == "alembic.ScriptDirectory", "Alembic itself read the scripts", alembic)
check(alembic["code_heads"] == [head] and body["code_head"] == head,
      "the reported head is the scripts' head", (alembic["code_heads"], head))
check(body["code_head"] != system_hardening.SCHEMA_VERSION,
      "and is not the constant it used to report", body["code_head"])
check(alembic["state"] == "unversioned" and alembic["versioned"] is False,
      "a never-stamped database says it is unversioned", alembic)
check(body["database_revision"] is None and body["heads_match"] is None,
      "with no revision and no verdict on matching", body)
check(body["status"] == "PASS", "an unversioned schema is judged by the schema check alone", body["status"])

# Compatibility: the fields older callers compare as integers keep their type,
# and now say what they are.
check(isinstance(body["current_version"], int) and body["current_version"] >= 3,
      "current_version is still the integer callers compare", body["current_version"])
check(body["current_version"] == body["record_list_version"] == len(system_hardening.MIGRATIONS),
      "and it is the length of the migration-record list", body["current_version"])
check(body["migrations"] and body["migrations"][-1]["applied_at"], "the record list is still returned", None)

# --- stamped at the head -------------------------------------------------------

with engine.begin() as connection:
    connection.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(64) NOT NULL)"))
    connection.execute(text("DELETE FROM alembic_version"))
    connection.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": head})

body = read()
check(body["alembic"]["state"] == "current", "a database at the head is current", body["alembic"])
check(body["database_revision"] == head and body["heads_match"] is True,
      "its revision is read from the database and matches", body)
check(body["status"] == "PASS", "and passes", body["status"])

# --- stamped at an older revision ------------------------------------------------

older = "0003_platform_job_leases"  # an old revision; never the head, so never moves
with engine.begin() as connection:
    connection.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": older})

body = read()
check(body["alembic"]["state"] == "different", "an older database is reported as different", body["alembic"])
check(body["database_revision"] == older and body["heads_match"] is False,
      "naming the revision it is at", body)
check(body["status"] == "WARN", "and the route warns, where it used to pass on a constant", body["status"])

# --- the head is read, not remembered ---------------------------------------------
#
# A copy of the scripts with one more revision on top: the route must report the
# new head without a restart, because the cache is keyed on the directory.

scratch = Path(tmpdir.name, "alembic")
shutil.copytree(system_hardening._ALEMBIC_DIR, scratch,
                ignore=shutil.ignore_patterns("__pycache__"))
original_dir = system_hardening._ALEMBIC_DIR
try:
    system_hardening._ALEMBIC_DIR = scratch
    check(read()["code_head"] == head, "a copy of the scripts has the same head", None)
    time.sleep(0.02)
    (scratch / "versions" / "9999_request_probe.py").write_text(
        f'revision = "9999_request_probe"\ndown_revision = "{head}"\n'
        "branch_labels = None\ndepends_on = None\n\n"
        "def upgrade():\n    pass\n\n\ndef downgrade():\n    pass\n",
        encoding="utf-8")
    os.utime(scratch / "versions", None)
    moved = read()
    check(moved["code_head"] == "9999_request_probe",
          "a revision added to the scripts moves the reported head", moved["alembic"])
    check(moved["alembic"]["state"] == "different" and moved["status"] == "WARN",
          "and the database is behind it", moved["alembic"])
finally:
    system_hardening._ALEMBIC_DIR = original_dir
    system_hardening._CODE_HEADS_CACHE.clear()

check(read()["code_head"] == head, "the real scripts are read again afterwards", None)

print(f"System migrations head verified: {passed} assertions passed.")
