"""An ontology health run folds each type's objects instead of holding the project.

`POST /ontology/health/run` loaded every object of each type as a full entity and kept
every type's list in a dict for the whole run, so one run held the project's objects. It
now reads the columns its checks use, in batches, and folds them into its counts. Measured
as the high-water mark of the session's identity map, which does not vary with the host,
and checked for the counts the corpus implies.

Run from the repository root:  python oms/test_ontology_health_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_health_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
PER_TYPE = 1_500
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


SCHEMA = {"code": {"type": "string", "required": True}, "rank": {"type": "integer"}}
with SessionLocal() as db:
    for type_id in ("pump", "valve"):
        db.add(models.ObjectType(id=type_id, project_id="default", display_name=type_id.title(), description="",
                                 properties=SCHEMA, created_at=0, updated_at=0))
    db.add(models.ObjectType(id="empty", project_id="default", display_name="Empty", description="",
                             properties=SCHEMA, created_at=0, updated_at=0))
    db.commit()
    rows = []
    for type_id in ("pump", "valve"):
        for index in range(PER_TYPE):
            properties = {"rank": index if index % 4 else "high"}
            if index % 5:
                properties["code"] = f"{type_id}-{index}"
            rows.append({
                "id": f"{type_id}_{index:05d}", "project_id": "default", "object_type_id": type_id,
                "properties": properties, "source_asset_id": "ds" if type_id == "pump" and index % 2 else None,
                "materialization_id": None, "is_active": True, "retired_at": None, "lineage": {},
                # Every third object was last refreshed long ago.
                "created_at": 1 if index % 3 == 0 else 2_000_000_000, "updated_at": 1 if index % 3 == 0 else 2_000_000_000,
            })
    db.execute(models.ObjectInstance.__table__.insert(), rows)
    db.commit()

with IdentityMapWatch() as watch:
    response = client.post("/ontology/health/run", json={"project_id": "default"})
check(response.status_code == 200, "the health run answers", response.text[:300])
check(watch.peak <= CEILING, f"the run held at most {CEILING} objects, not {2 * PER_TYPE}", watch.peak)
run = response.json()
summary = run["metrics"]
findings = run["findings"]


def finding(code, type_id):
    return next((f for f in findings if f["code"] == code and f["object_type_id"] == type_id), None)


check(summary.get("objects") == 2 * PER_TYPE, "every object is counted", summary)
check(summary.get("lineage_coverage") == round((PER_TYPE // 2) / (2 * PER_TYPE), 4), "lineage coverage", summary)
missing = len([i for i in range(PER_TYPE) if i % 5 == 0])
mismatched = len([i for i in range(PER_TYPE) if i % 4 == 0])
stale = len([i for i in range(PER_TYPE) if i % 3 == 0])
for type_id in ("pump", "valve"):
    check((finding("REQUIRED_VALUE_MISSING", type_id) or {}).get("count") == missing,
          f"{type_id}: missing required values", finding("REQUIRED_VALUE_MISSING", type_id))
    check((finding("RUNTIME_TYPE_MISMATCH", type_id) or {}).get("count") == mismatched,
          f"{type_id}: values of the wrong type", finding("RUNTIME_TYPE_MISMATCH", type_id))
    stale_finding = finding("STALE_OBJECTS", type_id) or {}
    check(stale_finding.get("count") == stale and f"{stale} of {PER_TYPE} objects" in stale_finding.get("detail", ""),
          f"{type_id}: stale objects", stale_finding)
check(finding("MISSING_OBJECT_LINEAGE", "pump") is None, "a type with sourced objects has lineage")
check((finding("MISSING_OBJECT_LINEAGE", "valve") or {}).get("count") == PER_TYPE, "a type with none lacks it",
      finding("MISSING_OBJECT_LINEAGE", "valve"))
check(finding("NO_RUNTIME_OBJECTS", "empty") is not None and finding("NO_RUNTIME_OBJECTS", "pump") is None,
      "only the empty type has no objects")

print(f"ontology health bounds: {passed} checks passed")
