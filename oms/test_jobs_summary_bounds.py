"""The jobs summary counts jobs and leases in SQL.

`GET /jobs/summary` loaded every job the caller can see as a full row, payload and result
included, to count them by status and type and find the oldest queued one, then loaded the
leases of all of them through a list of every job id. It now counts and finds the oldest in
SQL and matches leases to the caller's jobs with a join. Running jobs are read to reap stale
ones, and since K10 of GOAL_CONTINUOUS their leases are read 500 jobs a query rather than one
query per running job. Measured as the high-water mark of the
session's identity map, and checked against the counts worked out here.

Run from the repository root:  python oms/test_jobs_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'jobs_summary_bounds.db')}"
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
CEILING = 80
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
from collections import Counter  # noqa: E402

from app import platform_runtime  # noqa: E402

NOW = int(time.time())
RUNNING = 20
STATUSES = ["QUEUED", "SUCCEEDED", "FAILED", "SUCCEEDED", "CANCELLED"]
TYPES = ["pipeline.run", "model.train", "export"]
jobs = []
for index in range(CORPUS):
    status = "RUNNING" if index < RUNNING else STATUSES[index % len(STATUSES)]
    jobs.append({"id": f"job_{index:05d}", "project_id": "analytics" if index % 7 == 0 else "default",
                 "job_type": TYPES[index % len(TYPES)], "status": status, "actor": "tester",
                 "payload": {"padding": "x" * 60}, "result": {"n": index}, "attempt": 1, "progress": 0,
                 "created_at": NOW - 10_000 + ((index * 7919) % CORPUS), "updated_at": NOW,
                 "started_at": NOW - 5 if status == "RUNNING" else None})
leases = [
    {"id": f"lease_{index:05d}", "job_id": f"job_{index:05d}", "worker_id": f"worker_{index % 6}",
     "token": f"token_{index}", "claimed_at": NOW - 5, "heartbeat_at": NOW, "expires_at": NOW + 3_600}
    for index in range(RUNNING)
]
with SessionLocal() as db:
    db.execute(platform_runtime.PlatformJob.__table__.insert(), jobs)
    db.execute(platform_runtime.PlatformJobLease.__table__.insert(), leases)
    db.commit()

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/jobs/summary")
check(response.status_code == 200, "the summary answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every job", watch.peak)
check(statements.count <= STATEMENT_CEILING, "no statement per job, running ones included", statements.count)
check(body["reaped_stale_jobs"] == 0, "no running job was stale", body["reaped_stale_jobs"])
check(body["counts"] == dict(Counter(row["status"] for row in jobs)), "jobs by status as the old count", body["counts"])
by_type = {}
for row in jobs:
    by_type.setdefault(row["job_type"], Counter())[row["status"]] += 1
check(body["by_job_type"] == {key: dict(value) for key, value in by_type.items()}, "jobs by type and status as the old count", body["by_job_type"])
check(body["active_leases"] == RUNNING, "every lease counted", body["active_leases"])
check(body["active_workers"] == 6, "every leasing worker counted once", body["active_workers"])
oldest = min(row["created_at"] for row in jobs if row["status"] == "QUEUED")
check(abs(body["oldest_queued_seconds"] - (body["last_updated"] - oldest)) <= 0, "the oldest queued job's age", (body["oldest_queued_seconds"], body["last_updated"] - oldest))

print(f"Jobs summary bounds verified: {passed} checks passed.")
