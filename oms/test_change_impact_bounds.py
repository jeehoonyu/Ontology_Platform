"""An ontology change-impact report counts populated values without loading the type.

`POST /ontology/changes/impact` counted how many existing values a destructive property
change would orphan by loading every object of the type as an ORM entity. It now reads
only each row's property map, in batches, and keeps the count. Measured as the high-water
mark of the session's identity map, which does not vary with the host.

Run from the repository root:  python oms/test_change_impact_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'change_impact_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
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


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}, "legacy": {"type": "string"}},
                             created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump",
        "properties": {"site": "north", **({"legacy": "x", "old": 1} if index % 3 == 0 else {})},
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()


def impact(changes):
    with IdentityMapWatch() as watch:
        response = client.post("/ontology/changes/impact", json={"object_type_id": "pump", "changes": changes})
    check(response.status_code == 200, "the report answers", response.text[:300])
    check(watch.peak <= CEILING, f"the report held at most {CEILING} objects, not {CORPUS}", watch.peak)
    return response.json()


def populated(report):
    warning = next((w for w in report["warnings"] if w["code"] == "POPULATED_VALUES"), None)
    return int(warning["message"].split()[0]) if warning else 0


report = impact([{"operation": "delete", "property_name": "legacy"}])
check(populated(report) == 1000, "a third of the objects hold the property", report["warnings"])
check(report["severity"] == "HIGH", "a destructive change over held values is high", report["severity"])

report = impact([{"operation": "delete", "property_name": "legacy"}, {"operation": "archive", "field": "old"}])
check(populated(report) == 2000, "each affected property's values are counted", report["warnings"])

report = impact([{"operation": "delete", "property_name": "absent"}])
check(populated(report) == 0, "a property no object holds orphans nothing", report["warnings"])

report = impact([{"operation": "add", "property_name": "new"}])
check(populated(report) == 0 and report["severity"] == "LOW", "an additive change reads no values", report)

print(f"change impact bounds: {passed} checks passed")
