"""Listing model monitors reads only each monitor's newest run.

`GET /modelops/monitors` showed each monitor's latest run by loading every monitor run in
the database, in every project, with its profiles and metrics, and keeping the last one per
monitor. Runs grow with every check. It now reads only the newest run of each listed
monitor, in batches of monitors, and only in that monitor's own project. Measured as the
high-water mark of the session's identity map, and checked against the newest runs worked
out here.

Run from the repository root:  python oms/test_monitor_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'monitor_list_bounds.db')}"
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


from app.modelops import ModelMonitor, ModelMonitorRun  # noqa: E402

MONITORS = 12
with SessionLocal() as db:
    db.execute(ModelMonitor.__table__.insert(), [
        {"id": f"monitor_{index:02d}", "project_id": "default" if index % 3 else "analytics", "display_name": f"Monitor {index}",
         "description": None, "objective_id": "objective", "deployment_id": None, "baseline_asset_id": "baseline",
         "feature_fields": [], "prediction_field": "prediction", "target_field": None, "thresholds": {}, "enabled": True,
         "created_at": 1, "updated_at": index}
        for index in range(MONITORS)
    ])
    runs = [
        {"id": f"run_{index:05d}", "project_id": "default" if (index % MONITORS) % 3 else "analytics",
         "monitor_id": f"monitor_{index % MONITORS:02d}", "objective_id": "objective", "deployment_id": None,
         "baseline_asset_id": "baseline", "current_asset_id": "current", "baseline_profile": {"padding": "x" * 60},
         "current_profile": {}, "drift_metrics": {}, "quality_metrics": {}, "alerts": [],
         "status": "PASS" if index % 5 else "ALERT",
         # Out of order, so the newest run of a monitor is not its last inserted.
         "created_at": (index * 7919) % CORPUS}
        for index in range(CORPUS)
        if index % MONITORS != MONITORS - 1  # the last monitor has never run
    ]
    # A run filed under another project than its monitor's, newer than all the others, is
    # not that monitor's latest run.
    runs.append({**runs[0], "id": "run_misfiled", "project_id": "elsewhere", "created_at": CORPUS * 10})
    db.execute(ModelMonitorRun.__table__.insert(), runs)
    db.commit()

newest = {}
for row in runs:
    if row["project_id"] != ("default" if int(row["monitor_id"][-2:]) % 3 else "analytics"):
        continue
    if row["monitor_id"] not in newest or row["created_at"] >= newest[row["monitor_id"]]["created_at"]:
        newest[row["monitor_id"]] = row

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/modelops/monitors")
check(response.status_code == 200, "the list answers", response.text[:300])
body = response.json()
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every run", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(len(body) == MONITORS, "every monitor listed", len(body))
latest = {row["id"]: (row["latest_run"] or {}).get("id") for row in body}
check(latest == {f"monitor_{index:02d}": (newest[f"monitor_{index:02d}"]["id"] if f"monitor_{index:02d}" in newest else None)
                 for index in range(MONITORS)}, "each monitor's newest run in its own project", latest)
check(latest[f"monitor_{MONITORS - 1:02d}"] is None, "a monitor that never ran has no latest run")
check("run_misfiled" not in latest.values(), "a run filed under another project is not shown")

print(f"Monitor list bounds verified: {passed} checks passed.")
