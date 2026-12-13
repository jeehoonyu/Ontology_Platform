"""A schedule's metrics count its builds in SQL.

`GET /schedules/{id}/metrics` loaded every build the schedule has run as a full row, metrics
included, to count them by outcome and read the newest one's time and status. A schedule's
builds only grow. It now counts by status in SQL and reads only the newest build's time and
status. Measured as the high-water mark of the session's identity map, and checked against
the counts worked out here.

Run from the repository root:  python oms/test_schedule_metrics_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'schedule_metrics_bounds.db')}"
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


from app.schedules import Build, Schedule  # noqa: E402

STATUSES = ["success", "SUCCESS", "failed", "ignored", "queued", "Failed", "success"]
with SessionLocal() as db:
    db.add(Schedule(id="nightly", project_id="default", display_name="Nightly", target_type="pipeline",
                    target_id="pipeline_1", trigger_type="cron", cron="0 2 * * *", enabled=True, created_at=1, updated_at=1))
    db.add(Schedule(id="quiet", project_id="default", display_name="Quiet", target_type="pipeline",
                    target_id="pipeline_2", trigger_type="cron", cron="0 3 * * *", enabled=True, created_at=1, updated_at=1))
    db.commit()
    builds = [
        {"id": f"build_{index:05d}", "project_id": "default", "schedule_id": "nightly" if index % 10 else "other",
         "target_type": "pipeline", "target_id": "pipeline_1", "status": STATUSES[index % len(STATUSES)],
         "triggered_by": "schedule", "metrics": {"padding": "x" * 60},
         # Created in a shuffled order, so the newest is not the last inserted.
         "created_at": (index * 7919) % CORPUS, "completed_at": None}
        for index in range(CORPUS)
    ]
    db.execute(Build.__table__.insert(), builds)
    db.commit()

mine = [row for row in builds if row["schedule_id"] == "nightly"]
outcomes = {}
for row in mine:
    outcomes[row["status"].lower()] = outcomes.get(row["status"].lower(), 0) + 1
newest = max(mine, key=lambda row: row["created_at"])

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/schedules/nightly/metrics")
check(response.status_code == 200, "the metrics answer", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every build", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(body["total"] == len(mine), "every build of the schedule counted, and no other", body["total"])
check((body["success"], body["failed"], body["ignored"]) == (outcomes["success"], outcomes["failed"], outcomes["ignored"]),
      "outcomes counted whatever their case", body)
check((body["last_run"], body["last_status"]) == (newest["created_at"], newest["status"]), "the newest build's time and status", body)

response = client.get("/schedules/quiet/metrics")
check(response.status_code == 200, "a schedule with no builds answers", response.text[:300])
body = response.json()
check((body["total"], body["success"], body["last_run"], body["last_status"]) == (0, 0, None, None), "and counts nothing", body)

print(f"Schedule metrics bounds verified: {passed} checks passed.")
