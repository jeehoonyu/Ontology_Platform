"""The imports summary counts import jobs in SQL.

`GET /imports/summary` loaded every import job the caller can see as a full row, staged
records and preview rows included, to count them by status. It now counts them grouped in
SQL and reads only the 25 newest jobs it shows. Measured as the high-water mark of the
session's identity map, and checked against the counts worked out here.

Run from the repository root:  python oms/test_imports_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'imports_summary_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 40
STATEMENT_CEILING = 20
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False



class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


from collections import Counter  # noqa: E402

from app import imports_ops  # noqa: E402
from app.imports_ops import ImportJob  # noqa: E402

STATUSES = ["READY", "VALIDATED", "PROMOTED", "FAILED", "READY"]
PROJECTS = ["default", "default", "analytics"]
jobs = [
    {"id": f"import_{index:05d}", "project_id": PROJECTS[index % len(PROJECTS)], "source_type": "csv",
     "filename": f"file_{index}.csv", "display_name": f"Import {index}", "target_dataset_id": None,
     "status": STATUSES[index % len(STATUSES)], "inferred_schema": {"a": "string"},
     "preview_rows": [{"a": index}], "validation_errors": [], "records": [{"a": n} for n in range(10)],
     "created_at": (index * 7919) % CORPUS, "updated_at": 1, "promoted_at": None}
    for index in range(CORPUS)
]
with SessionLocal() as db:
    imports_ops._ensure_tables(db)
    db.execute(ImportJob.__table__.insert(), jobs)
    db.commit()

for params in ({}, {"project_id": "analytics"}):
    chosen = [row for row in jobs if not params or row["project_id"] == params["project_id"]]
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/imports/summary", params=params)
    label = params.get("project_id", "every project")
    check(response.status_code == 200, f"{label}: the summary answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} jobs, not every import", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    check(body["counts"] == dict(Counter(row["status"] for row in chosen)), f"{label}: jobs by status as the old count", body["counts"])
    newest = [row["id"] for row in sorted(chosen, key=lambda row: row["created_at"], reverse=True)[:25]]
    check([row["id"] for row in body["latest_jobs"]] == newest, f"{label}: the 25 newest jobs", [row["id"] for row in body["latest_jobs"]][:5])

print(f"Imports summary bounds verified: {passed} checks passed.")
