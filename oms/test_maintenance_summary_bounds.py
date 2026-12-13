"""The maintenance summary drops closed work orders as it reads them.

`GET /domains/maintenance/summary`, which the Command Center also reads, loaded every work
order as a full entity to list the open ones, and closed orders only pile up over time.
The orders are now read as two columns in batches, and a closed one is dropped as soon as
it is read. Measured as the high-water mark of the session's identity map, and checked
for the open orders the corpus implies.

Run from the repository root:  python oms/test_maintenance_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'maintenance_summary_bounds.db')}"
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



def status(index):
    # Nineteen of every twenty orders are closed.
    return "OPEN" if index % 20 == 0 else "CLOSED"


with SessionLocal() as db:
    db.add(models.ObjectType(id="work_order", project_id="default", display_name="Work order", description="",
                             properties={"status": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"wo_{index:05d}", "project_id": "default", "object_type_id": "work_order",
         "properties": {"status": status(index), "title": f"Order {index}", "priority": index % 3, "asset_id": f"a{index % 9}"},
         "lineage": {}, "created_at": 1, "updated_at": 1}
        for index in range(CORPUS)
    ])
    db.commit()

with IdentityMapWatch() as watch:
    response = client.get("/domains/maintenance/summary")
check(response.status_code == 200, "the summary answers", response.text[:300])
check(watch.peak <= CEILING, f"the summary held at most {CEILING} objects, not {CORPUS}", watch.peak)
summary = response.json()
open_ids = [f"wo_{index:05d}" for index in range(CORPUS) if status(index) == "OPEN"]
listed = summary["open_work_orders"]
check(sorted(order["id"] for order in listed) == open_ids, "every open order is listed, and no closed one", len(listed))
first = next(order for order in listed if order["id"] == "wo_00020")
check(first == {"id": "wo_00020", "title": "Order 20", "priority": 2, "status": "OPEN", "asset_id": "a2"},
      "an open order keeps its title, priority, status and asset", first)
check(summary["object_counts"]["work_order"] == CORPUS, "the work order count covers closed orders too", summary["object_counts"])

print(f"Maintenance summary bounds verified: {passed} checks passed.")
