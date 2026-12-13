"""The ingestion summary counts and sums runs in SQL.

`GET /ingestion/summary` loaded every ingestion run in the project as a full row, metrics
included, to count them by status and add up records, bytes and cost, and a project's runs
only grow. It now counts and sums per status in SQL. Measured as the high-water mark of the
session's identity map, and checked against the totals the old loop gave.

Run from the repository root:  python oms/test_ingestion_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ingestion_summary_bounds.db')}"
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
CEILING = 10
STATEMENT_CEILING = 10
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


from app.ingestion_runtime import IngestionRun  # noqa: E402

STATUSES = ["SUCCEEDED", "FAILED", "QUEUED", "RUNNING", "SUCCEEDED"]
runs = [
    {"id": f"run_{project}_{index:05d}", "project_id": project, "job_id": None, "idempotency_key": f"key_{project}_{index}",
     "run_type": "batch", "resource_type": "data_asset", "resource_id": f"asset_{index % 9}",
     "status": STATUSES[index % len(STATUSES)], "records_in": index, "records_out": index % 97,
     "bytes_processed": (index * 37) % 10_007, "estimated_cost_usd": (index % 13) * 0.0001234,
     "metrics": {"padding": "x" * 60}, "error": None, "created_at": index, "started_at": None, "completed_at": None}
    for project, size in (("default", CORPUS), ("elsewhere", 500))
    for index in range(size)
]
with SessionLocal() as db:
    db.execute(IngestionRun.__table__.insert(), runs)
    db.commit()

mine = [row for row in runs if row["project_id"] == "default"]
counts = {}
for row in mine:
    counts[row["status"]] = counts.get(row["status"], 0) + 1

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/ingestion/summary", params={"project_id": "default"})
check(response.status_code == 200, "the summary answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every run", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(body["runs"] == len(mine), "every run in the project counted, and no other", body["runs"])
check(body["status_counts"] == counts, "runs by status as the old count", body["status_counts"])
check(body["records_processed"] == sum(row["records_out"] for row in mine), "records added up", body["records_processed"])
check(body["bytes_processed"] == sum(row["bytes_processed"] for row in mine), "bytes added up", body["bytes_processed"])
check(abs(body["estimated_cost_usd"] - round(sum(row["estimated_cost_usd"] for row in mine), 8)) < 1e-7,
      "cost added up", body["estimated_cost_usd"])

empty = client.get("/ingestion/summary", params={"project_id": "nobody"})
if empty.status_code == 200:
    check(empty.json()["runs"] == 0 and empty.json()["records_processed"] == 0
          and empty.json()["estimated_cost_usd"] == 0, "a project with no runs adds up to zero", empty.json())

print(f"Ingestion summary bounds verified: {passed} checks passed.")
