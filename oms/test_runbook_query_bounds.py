"""A runbook's `query_objects` step reads its first matches, not the whole type.

The step kept `limit` objects but loaded every object of the type in the runbook's
project first, so each run held the table in memory. It now streams and stops at the
limit. Measured as the high-water mark of the session's identity map, which does not
vary with the host, and checked for the same rows and count as before.

Run from the repository root:  python oms/test_runbook_query_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'runbook_query_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, models_action, ops_control  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402,F401  (creates every table)

models.Base.metadata.create_all(bind=engine)
models_action.Base.metadata.create_all(bind=engine)

CORPUS = 3_000
CEILING = 1_000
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


with SessionLocal() as db:
    ops_control._ensure_tables(db)
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump",
        "properties": {"site": "north" if index % 3 == 0 else "south", "rank": index},
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.add(ops_control.Runbook(id="north-pumps", project_id="default", display_name="North pumps", steps=[
        {"type": "query_objects", "object_type_id": "pump", "filters": {"site": "north"}, "limit": 5,
         "output": "pumps"}], enabled=True, created_at=0, updated_at=0))
    db.add(ops_control.Runbook(id="no-match", project_id="default", display_name="No match", steps=[
        {"type": "query_objects", "object_type_id": "pump", "filters": {"site": "east"}, "limit": 5,
         "output": "pumps"}], enabled=True, created_at=0, updated_at=0))
    db.commit()

with SessionLocal() as db:
    with IdentityMapWatch() as watch:
        result = ops_control.execute_runbook_inline(db, runbook_id="north-pumps", project_id="default", actor="test")
    check(result["status"] == "SUCCESS", "the run succeeds", result)
    step = result["step_results"][0]["result"]
    check(step["count"] == 5, "the step keeps its limit", step)
    check([obj["id"] for obj in step["objects"]] == [f"pump_{i:05d}" for i in (0, 3, 6, 9, 12)],
          "the first five north pumps, in order", step["objects"])
    check(watch.peak <= CEILING, f"the run held at most {CEILING} objects, not {CORPUS}", watch.peak)

with SessionLocal() as db:
    result = ops_control.execute_runbook_inline(db, runbook_id="no-match", project_id="default", actor="test")
    check(result["status"] == "SUCCESS", "the run succeeds", result)
    step = result["step_results"][0]["result"]
    check(step["count"] == 0 and step["objects"] == [], "a filter that matches nothing returns nothing", step)

print(f"runbook query bounds: {passed} checks passed")
