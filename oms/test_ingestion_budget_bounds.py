"""An ingestion budget check sums the window's usage in SQL.

Before each ingestion run, every budget of the project is checked against the usage of the
runs in its window. Each check loaded every succeeded run in the window as a full row,
metrics included, to add up one number, and with a day's window that is every run of the
day. The usage is now summed in SQL. Measured as the high-water mark of the session's
identity map, and checked against the usage the old loop gave and against the hard limit.

Run from the repository root:  python oms/test_ingestion_budget_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ingestion_budget_bounds.db')}"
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


import time  # noqa: E402

from fastapi import HTTPException  # noqa: E402
from app import ingestion_runtime  # noqa: E402
from app.ingestion_runtime import IngestionRun  # noqa: E402

NOW = int(time.time())
STATUSES = ["SUCCEEDED", "WARN", "FAILED", "QUEUED", "SUCCEEDED"]
runs = [
    {"id": f"run_{project}_{index:05d}", "project_id": project, "job_id": None, "idempotency_key": f"key_{project}_{index}",
     "run_type": "batch", "resource_type": "data_asset", "resource_id": "asset",
     "status": STATUSES[index % len(STATUSES)], "records_in": index % 101, "records_out": 0,
     "bytes_processed": (index * 37) % 10_007, "estimated_cost_usd": (index % 13) * 0.0001234,
     "metrics": {"padding": "x" * 60}, "error": None,
     # Every other run is older than an hour: inside the day's window, outside the hour's.
     "created_at": NOW - (7_200 if index % 2 else 60), "started_at": None, "completed_at": None}
    for project, size in (("default", CORPUS), ("elsewhere", 500))
    for index in range(size)
]
with SessionLocal() as db:
    db.execute(IngestionRun.__table__.insert(), runs)
    db.commit()

WINDOWS = {"records": 86_400, "bytes": 3_600, "estimated_cost_usd": 86_400}
COLUMNS = {"records": "records_in", "bytes": "bytes_processed", "estimated_cost_usd": "estimated_cost_usd"}
for metric, window in WINDOWS.items():
    response = client.put("/ingestion/budgets", json={
        "project_id": "default", "metric": metric, "limit_value": 1e12, "window_seconds": window, "enforcement": "HARD",
    })
    check(response.status_code == 200, f"the {metric} budget is set", response.text[:300])


def expected_usage(metric):
    cutoff = NOW - WINDOWS[metric]
    return sum(float(row[COLUMNS[metric]]) for row in runs
               if row["project_id"] == "default" and row["created_at"] >= cutoff and row["status"] in ("SUCCEEDED", "WARN"))


with SessionLocal() as db, IdentityMapWatch() as watch, StatementCount() as statements:
    checks = ingestion_runtime._budget_check(db, "default", 5, 1_000)
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every run in the window", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
by_metric = {row["metric"]: row for row in checks}
check(set(by_metric) == set(WINDOWS), "every budget checked", sorted(by_metric))
for metric in WINDOWS:
    usage = expected_usage(metric)
    check(usage > 0, f"the {metric} window has usage to sum", usage)
    check(abs(by_metric[metric]["usage"] - round(usage, 8)) < 1e-7, f"{metric} usage as the old sum, within its window and project", (by_metric[metric]["usage"], usage))
    check(by_metric[metric]["within_limit"], f"{metric} is within a large limit")

records_usage = expected_usage("records")
response = client.put("/ingestion/budgets", json={
    "project_id": "default", "metric": "records", "limit_value": records_usage + 3, "window_seconds": WINDOWS["records"], "enforcement": "HARD",
})
check(response.status_code == 200, "the records budget is tightened", response.text[:300])
with SessionLocal() as db:
    try:
        ingestion_runtime._budget_check(db, "default", 5, 1_000)
        refused = None
    except HTTPException as error:
        refused = error
check(refused is not None and refused.status_code == 429, "a run that would pass the hard limit is refused", refused)
with SessionLocal() as db:
    passed_check = {row["metric"]: row for row in ingestion_runtime._budget_check(db, "default", 3, 1_000)}
check(passed_check["records"]["within_limit"] and passed_check["records"]["projected"] == round(records_usage + 3, 8),
      "a run that just meets the hard limit passes", passed_check["records"])
with SessionLocal() as db:
    nothing = ingestion_runtime._budget_check(db, "nobody", 5, 1_000)
check(nothing == [], "a project with no budgets has no checks", nothing)

print(f"Ingestion budget bounds verified: {passed} checks passed.")
