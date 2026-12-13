"""The operations summary counts open alerts and incidents in SQL.

`GET /ops/summary` loaded every open alert and every open incident the caller can see as
full rows, to count them, count alerts by severity and show ten of each. It now counts in
SQL and reads only the ten of each it shows, newest first. Measured as the high-water mark
of the session's identity map, and checked against the counts and the newest rows worked
out here.

Run from the repository root:  python oms/test_ops_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ops_summary_bounds.db')}"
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
CEILING = 60
STATEMENT_CEILING = 60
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


from app import ops_control  # noqa: E402
from app.ops_control import AlertEvent, Incident  # noqa: E402

SEVERITIES = ["critical", "high", "medium", "low", "high"]
ALERT_STATUSES = ["OPEN", "OPEN", "ACKED", "OPEN", "RESOLVED"]
INCIDENT_STATUSES = ["OPEN", "INVESTIGATING", "RESOLVED", "OPEN", "CLOSED", "MITIGATED"]
alerts = [
    {"id": f"alert_{index:05d}", "project_id": "default", "rule_id": "rule", "event_id": f"event_{index}", "source": "test",
     "severity": SEVERITIES[index % len(SEVERITIES)], "status": ALERT_STATUSES[index % len(ALERT_STATUSES)],
     "title": f"Alert {index}", "message": "x" * 40, "subject_type": None, "subject_id": None,
     "object_type_id": None, "object_id": None, "payload": {"n": index},
     # Created in a shuffled order, so the newest are not the last inserted.
     "created_at": (index * 7919) % CORPUS, "updated_at": 1}
    for index in range(CORPUS)
]
incidents = [
    {"id": f"incident_{index:05d}", "project_id": "default", "display_name": f"Incident {index}", "description": None,
     "severity": "medium", "status": INCIDENT_STATUSES[index % len(INCIDENT_STATUSES)], "owner": None,
     "linked_objects": [], "alert_ids": [], "approval_ids": [], "runbook_execution_ids": [], "timeline": [{"n": index}],
     "created_at": index, "updated_at": (index * 104729) % CORPUS}
    for index in range(CORPUS)
]
with SessionLocal() as db:
    ops_control._ensure_tables(db)
    db.execute(AlertEvent.__table__.insert(), alerts)
    db.execute(Incident.__table__.insert(), incidents)
    db.commit()

open_alerts = [row for row in alerts if row["status"] == "OPEN"]
severity_counts = {}
for row in open_alerts:
    severity_counts[row["severity"]] = severity_counts.get(row["severity"], 0) + 1
newest_alerts = [row["id"] for row in sorted(open_alerts, key=lambda row: (row["created_at"], row["id"]), reverse=True)[:10]]
open_incidents = [row for row in incidents if row["status"] not in ("RESOLVED", "CLOSED")]
newest_incidents = [row["id"] for row in sorted(open_incidents, key=lambda row: (-row["updated_at"], -row["created_at"], row["id"]))[:10]]

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/ops/summary")
check(response.status_code == 200, "the summary answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every open alert and incident", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(body["open_alerts"] == len(open_alerts), "every open alert counted", body["open_alerts"])
check(body["severity_counts"] == severity_counts, "open alerts by severity as the old count", body["severity_counts"])
check(body["open_incidents"] == len(open_incidents), "every open incident counted", body["open_incidents"])
check([row["id"] for row in body["latest_alerts"]] == newest_alerts, "the ten newest open alerts", [row["id"] for row in body["latest_alerts"]])
check([row["id"] for row in body["latest_incidents"]] == newest_incidents, "the ten most recently updated open incidents", [row["id"] for row in body["latest_incidents"]])
check(all(row["status"] == "OPEN" for row in body["latest_alerts"]), "only open alerts are shown")

print(f"Ops summary bounds verified: {passed} checks passed.")
