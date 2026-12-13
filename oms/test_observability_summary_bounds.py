"""The observability summary counts traces and metrics in SQL.

`GET /observability/summary` loaded every trace, with its spans, and every metric as full
entities to count them by status and subject type, and both tables only grow. It now
counts them grouped in SQL, with an empty value counted as "unknown" as before. Measured as
the high-water mark of the session's identity map, and checked against the old counts
worked out here.

Run from the repository root:  python oms/test_observability_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'observability_summary_bounds.db')}"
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


from app.observability import PlatformMetric, PlatformTrace  # noqa: E402

STATUSES = ["ok", "error", "", "degraded", "ok", "unknown"]
SUBJECTS = ["pipeline", "", "action", "model", "pipeline"]
traces = [(f"trace_{index}", STATUSES[index % len(STATUSES)]) for index in range(CORPUS)]
metrics = [(f"metric_{index}", SUBJECTS[index % len(SUBJECTS)]) for index in range(CORPUS + 7)]
with SessionLocal() as db:
    db.execute(PlatformTrace.__table__.insert(), [
        {"id": trace_id, "workflow": "w", "spans": [{"name": "step", "n": index} for index in range(5)],
         "status": status, "created_at": 1}
        for trace_id, status in traces
    ])
    db.execute(PlatformMetric.__table__.insert(), [
        {"id": metric_id, "subject_type": subject, "subject_id": "s", "name": "m", "value": 1.0, "created_at": 1}
        for metric_id, subject in metrics
    ])
    db.commit()


def old_counts(values):
    counts = {}
    for value in values:
        key = value or "unknown"
        counts[key] = counts.get(key, 0) + 1
    return counts


with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/observability/summary")
check(response.status_code == 200, "the summary answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every trace and metric", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(body["total_traces"] == len(traces), "every trace counted", body["total_traces"])
check(body["total_metrics"] == len(metrics), "every metric counted", body["total_metrics"])
check(body["trace_status_counts"] == old_counts(status for _, status in traces),
      "traces by status as the old count, an empty status as unknown", body["trace_status_counts"])
check(body["metric_subject_type_counts"] == old_counts(subject for _, subject in metrics),
      "metrics by subject type as the old count", body["metric_subject_type_counts"])

print(f"Observability summary bounds verified: {passed} checks passed.")
