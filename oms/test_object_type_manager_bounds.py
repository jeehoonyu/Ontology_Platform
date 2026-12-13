"""The Ontology Manager's object type page lists source assets without loading the type.

The page state behind `GET /ui-state/ontology/object-types/{id}`, which every Manager
edit also returns, read every object of the type as a full entity to list the distinct
datasets its objects came from. SQL now returns the distinct source asset ids alone.
Measured as the high-water mark of the session's identity map, and checked for the
assets and counts the corpus implies.

Run from the repository root:  python oms/test_object_type_manager_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_type_manager_bounds.db')}"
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



def source(index):
    # Every third object came from one of four datasets; some carry an empty source.
    if index % 3 == 0:
        return f"ds_{index % 4}"
    return "" if index % 11 == 0 else None


with SessionLocal() as db:
    db.add(models.ObjectType(id="gauge", project_id="default", display_name="Gauge", description="",
                             properties={"code": {"type": "string"}}, created_at=0, updated_at=0))
    db.add(models.ObjectType(id="dial", project_id="default", display_name="Dial", description="",
                             properties={"code": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"gauge_{index:05d}", "project_id": "default", "object_type_id": "gauge", "properties": {"code": "x"},
         "source_asset_id": source(index), "lineage": {}, "created_at": 1, "updated_at": 1}
        for index in range(CORPUS)
    ] + [
        {"id": f"dial_{index}", "project_id": "default", "object_type_id": "dial", "properties": {"code": "x"},
         "source_asset_id": "ds_dial", "lineage": {}, "created_at": 1, "updated_at": 1}
        for index in range(5)
    ])
    db.commit()

with IdentityMapWatch() as watch:
    response = client.get("/ui-state/ontology/object-types/gauge")
check(response.status_code == 200, "the page state answers", response.text[:300])
check(watch.peak <= CEILING, f"the page held at most {CEILING} objects, not {CORPUS}", watch.peak)
cards = response.json()["cards"]
datasources = cards["datasources"]
check([row["asset_id"] for row in datasources["rows"]] == ["ds_0", "ds_1", "ds_2", "ds_3"],
      "each source dataset is listed once, in order", datasources)
check(all(row["status"] == "materialized" for row in datasources["rows"]), "the datasets are materialized", datasources)
check(datasources["count"] == 4, "the datasource count leaves out empty sources", datasources)
check(cards["observability"]["object_count"] == CORPUS, "every object is counted", cards["observability"])
check("ds_dial" not in str(datasources), "another type's dataset is not listed", datasources)

with IdentityMapWatch() as watch:
    response = client.get("/ui-state/ontology/object-types/dial")
check(response.status_code == 200 and response.json()["cards"]["datasources"]["count"] == 1, "a small type lists its one dataset",
      response.text[:300])

print(f"Object type manager bounds verified: {passed} checks passed.")
