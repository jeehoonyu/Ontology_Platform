"""The runtime summary reads its job history as columns in batches.

`GET /runtime/observability/summary`, which the Runtime Operations page also reads, first
backfilled observations by loading every job of the project and every observation as
entities, then loaded every observation again to count statuses, sum costs and take
percentiles; an SLO evaluation loaded its window the same way. The backfill now reads
only the jobs with no observation yet, and the summary and each SLO read the columns they
need in batches. Measured as the high-water mark of the session's identity map, and
checked against the old summary worked out here.

Run from the repository root:  python oms/test_runtime_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'runtime_summary_bounds.db')}"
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
CEILING = 100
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


import math  # noqa: E402
import time  # noqa: E402

from app import platform_runtime, runtime_observability  # noqa: E402

NOW = int(time.time()) - 60
STATUSES = ["SUCCEEDED", "FAILED", "CANCELLED", "RUNNING", "QUEUED"]
jobs = {}
observations = {}
for index in range(CORPUS):
    job_id = f"job_{index:05d}"
    status = STATUSES[index % 5]
    jobs[job_id] = status
    if index % 300 == 7:
        continue  # never observed: the summary backfills it
    observations[job_id] = {
        "status": status, "duration_ms": (index * 37) % 5000, "queue_latency_ms": (index * 13) % 900,
        "compute_seconds": index * 0.01, "token_units": index * 0.5, "record_units": float(index % 17),
        "estimated_cost_usd": index * 0.00001,
        "spans": [{"name": "run", "metrics": {"worker_id": f"w{index % 6}"}}] if index % 4 == 0 else [{"name": "queue"}],
    }
missing = sorted(set(jobs) - set(observations))
for job_id in missing:
    jobs[job_id] = "QUEUED"

with SessionLocal() as db:
    db.execute(platform_runtime.PlatformJob.__table__.insert(), [
        {"id": job_id, "project_id": "default", "job_type": "pipeline.run", "status": status, "actor": "tester",
         "payload": {}, "result": {}, "attempt": 1, "progress": 0, "created_at": 1, "updated_at": 1}
        for job_id, status in jobs.items()
    ])
    db.execute(runtime_observability.RuntimeJobObservation.__table__.insert(), [
        {"id": f"obs_{job_id}", "project_id": "default", "job_id": job_id, "correlation_id": job_id,
         "job_type": "pipeline.run", "actor": "tester", "attempt": 1, "progress": 0, "metrics": {},
         "error": None, "created_at": NOW, "updated_at": NOW, "completed_at": None, **values}
        for job_id, values in observations.items()
    ])
    db.commit()

for job_id in missing:
    observations[job_id] = {"status": "QUEUED", "duration_ms": 0, "queue_latency_ms": 0, "compute_seconds": 0.0,
                            "token_units": 0.0, "record_units": 0.0, "estimated_cost_usd": 0.0, "spans": []}


def percentile(values, share):
    if not values:
        return 0.0
    ordered = sorted(values)
    return float(ordered[max(0, min(len(ordered) - 1, math.ceil(share * len(ordered)) - 1))])


rows = list(observations.values())
terminal = [row for row in rows if row["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}]
expected = {
    "total_jobs": len(rows),
    "status_counts": {status: sum(1 for row in rows if row["status"] == status) for status in STATUSES},
    "availability": round(sum(1 for row in terminal if row["status"] == "SUCCEEDED") / len(terminal), 6),
    "latency_p95_ms": percentile([row["duration_ms"] for row in terminal], 0.95),
    "queue_p95_ms": percentile([row["queue_latency_ms"] for row in rows], 0.95),
    "compute_seconds": round(sum(row["compute_seconds"] for row in rows), 6),
    "token_units": round(sum(row["token_units"] for row in rows), 6),
    "record_units": round(sum(row["record_units"] for row in rows), 6),
    "estimated_cost_usd": round(sum(row["estimated_cost_usd"] for row in rows), 8),
    "active_workers": len({span["metrics"]["worker_id"] for row in rows for span in row["spans"] if span.get("metrics")}),
}

for attempt in ("first", "second"):
    with IdentityMapWatch() as watch:
        response = client.get("/runtime/observability/summary", params={"project_id": "default"})
    label = f"the {attempt} summary"
    check(response.status_code == 200, f"{label}: answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the job history", watch.peak)
    for key, value in expected.items():
        got = body[key]
        same = math.isclose(got, value, rel_tol=1e-9, abs_tol=1e-9) if isinstance(value, float) else got == value
        check(same, f"{label}: {key} as the old summary", (got, value))

for metric, expected_value in (
        ("availability", sum(1 for row in terminal if row["status"] == "SUCCEEDED") / len(terminal)),
        ("error_rate", sum(1 for row in terminal if row["status"] == "FAILED") / len(terminal)),
        ("latency_p95_ms", expected["latency_p95_ms"]),
        ("queue_p95_ms", expected["queue_p95_ms"]),
        ("cost_usd", sum(row["estimated_cost_usd"] for row in rows)),
        ("throughput_per_minute", sum(1 for row in terminal if row["status"] == "SUCCEEDED") * 60.0 / 31536000)):
    made = client.post("/runtime/observability/slo-policies", json={
        "project_id": "default", "display_name": metric, "metric": metric, "operator": "gte", "threshold": 0,
        "window_seconds": 31536000})
    check(made.status_code == 201, f"an SLO on {metric} is made", made.text[:300])
    with IdentityMapWatch() as watch:
        evaluated = client.post(f"/runtime/observability/slo-policies/{made.json()['id']}/evaluate")
    check(evaluated.status_code == 200, f"the {metric} SLO evaluates", evaluated.text[:300])
    check(watch.peak <= CEILING, f"the {metric} SLO held at most {CEILING} rows", watch.peak)
    got = evaluated.json()["observed_value"]
    check(math.isclose(got, round(expected_value, 8), rel_tol=1e-9, abs_tol=1e-8),
          f"the {metric} SLO observes what the old evaluation did", (got, expected_value))

with SessionLocal() as db:
    count = db.query(runtime_observability.RuntimeJobObservation).count()
check(count == len(jobs), "the backfill observed each unobserved job once", count)

print(f"Runtime summary bounds verified: {passed} checks passed.")
