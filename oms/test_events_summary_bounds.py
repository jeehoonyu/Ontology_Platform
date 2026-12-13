"""The events summary counts events in SQL.

`GET /events/summary` loaded every operations event the caller can see as a full row,
payload included, to count them by source, severity and status and show the ten newest. It
now counts them in one grouped query and reads only the ten it shows. Measured as the
high-water mark of the session's identity map, and checked against the counts and the
newest events worked out here.

Run from the repository root:  python oms/test_events_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'events_summary_bounds.db')}"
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
CEILING = 30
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

from app import ops_control  # noqa: E402
from app.ops_control import OpsEvent  # noqa: E402

SOURCES = ["pipeline", "action", "stream", "model"]
SEVERITIES = ["info", "warning", "critical"]
STATUSES = ["OPEN", "ACKED", "RESOLVED", "OPEN", "OPEN"]
events = [
    {"id": f"event_{index:05d}", "project_id": "default", "source": SOURCES[index % len(SOURCES)],
     "event_type": "test", "severity": SEVERITIES[index % len(SEVERITIES)], "status": STATUSES[index % len(STATUSES)],
     "title": f"Event {index}", "message": "x" * 40, "subject_type": None, "subject_id": None,
     "object_type_id": None, "object_id": None, "payload": {"n": index, "padding": "y" * 40},
     # Created in a shuffled order, so the newest are not the last inserted.
     "created_at": (index * 7919) % CORPUS}
    for index in range(CORPUS)
]
with SessionLocal() as db:
    ops_control._ensure_tables(db)
    db.execute(OpsEvent.__table__.insert(), events)
    db.commit()

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/events/summary")
check(response.status_code == 200, "the summary answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every event", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(body["total"] == len(events), "every event counted", body["total"])
check(body["by_source"] == dict(Counter(row["source"] for row in events)), "events by source as the old count", body["by_source"])
check(body["by_severity"] == dict(Counter(row["severity"] for row in events)), "events by severity as the old count", body["by_severity"])
check(body["by_status"] == dict(Counter(row["status"] for row in events)), "events by status as the old count", body["by_status"])
newest = [row["id"] for row in sorted(events, key=lambda row: row["created_at"], reverse=True)[:10]]
check([row["id"] for row in body["latest"]] == newest, "the ten newest events, newest first", [row["id"] for row in body["latest"]])

print(f"Events summary bounds verified: {passed} checks passed.")
