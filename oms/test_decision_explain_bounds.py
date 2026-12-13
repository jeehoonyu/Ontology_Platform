"""Explaining an object reads its snapshot summary without loading every snapshot.

`GET /decision/objects/{object_type_id}/{object_id}/explain` reports how many snapshots the
object has, when it was first and last seen, and its last event. It loaded every snapshot of
the object, properties and lineage included, to read those four values, and it does the same
for every object a batch explanation covers. It now counts the snapshots and reads only the
first and last snapshot's time and event. Measured as the high-water mark of the session's
identity map, and checked against the values worked out here.

Run from the repository root:  python oms/test_decision_explain_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'decision_explain_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.decision_intelligence import ObjectSnapshot  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 60
STATEMENT_CEILING = 40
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


with SessionLocal() as db:
    db.add(models.ObjectType(id="asset", project_id="default", display_name="asset", description="",
                             properties={}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": "asset", "properties": {"name": object_id},
         "lineage": {}, "created_at": 5, "updated_at": 7, "is_active": True}
        for object_id in ("pump_1", "pump_quiet")
    ])

    def snapshot(index, seq, created_at, **extra):
        return {"id": f"snap_{index:05d}", "project_id": "default", "object_id": "pump_1", "object_type_id": "asset",
                "properties": {"padding": "x" * 60, "seq": seq}, "lineage": {"step": index},
                "event_type": f"event_{seq % 7}", "actor": "system", "source_type": None, "source_id": None,
                "created_at": created_at, "seq": seq, **extra}

    # Inserted out of order, so the first and last by sequence are not the first and last rows.
    rows = [snapshot(index, (index * 7919) % CORPUS + 1, 1_000 + (index * 7919) % CORPUS) for index in range(CORPUS)]
    # The same object id under another type, under another project and another object: not its snapshots.
    rows.append(snapshot(CORPUS, CORPUS + 50, 99_999, object_type_id="valve"))
    rows.append(snapshot(CORPUS + 1, CORPUS + 51, 99_999, project_id="elsewhere"))
    rows.append(snapshot(CORPUS + 2, 0, 1, object_id="pump_2"))
    db.execute(ObjectSnapshot.__table__.insert(), rows)
    db.commit()

own = sorted(rows[:CORPUS], key=lambda row: row["seq"])
for object_id, expected in (
    ("pump_1", {"snapshot_count": CORPUS, "first_seen": own[0]["created_at"], "last_seen": own[-1]["created_at"],
                "last_event_type": own[-1]["event_type"]}),
    ("pump_quiet", {"snapshot_count": 0, "first_seen": 5, "last_seen": 7, "last_event_type": "current_state"}),
):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get(f"/decision/objects/asset/{object_id}/explain")
    check(response.status_code == 200, f"{object_id}: the explanation answers", response.text[:300])
    check(watch.peak <= CEILING, f"{object_id}: held at most {CEILING} rows, not every snapshot", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{object_id}: at most {STATEMENT_CEILING} statements", statements.count)
    check(response.json()["temporal_summary"] == expected, f"{object_id}: the snapshot summary",
          response.json()["temporal_summary"])

print(f"Decision explain bounds verified: {passed} checks passed.")
