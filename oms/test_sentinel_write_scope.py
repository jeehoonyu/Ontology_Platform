"""Sentinel case writes cannot reach another project's objects.

The case routes take caller-chosen ids, and Sentinel upserted by id alone: `POST /cases`
with the id of another project's object retyped it as a case and rewrote its properties,
and the evidence, task and finding routes did the same. The write routes also asked only
for `edit` somewhere, though every Sentinel write lands in the default project, and they
attached work to cases the caller could not see.

Run from the repository root:  python oms/test_sentinel_write_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'sentinel_write.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "sen-org", "display_name": "Sen Org"}), "org", 201)
ok(client.post("/tenancy/projects", json={"id": "beta-sen", "organization_id": "sen-org", "display_name": "beta"}), "beta", 201)
ok(client.post("/domains/sentinel/bootstrap", json={"actor": "setup"}), "bootstrap sentinel")

with SessionLocal() as db:
    db.add(models.ObjectType(id="beta-secret", project_id="beta-sen", display_name="S", description=None, properties={"salary": {"type": "number"}}, created_at=1, updated_at=1))
    db.flush()
    db.add(models.ObjectInstance(id="beta-row", project_id="beta-sen", object_type_id="beta-secret", properties={"salary": 250000}, lineage={}, created_at=1, updated_at=1))
    db.commit()

permissions = ["view", "edit", "execute"]
analyst = production_auth.Principal("sen-analyst", "Analyst", None, ["editor"], permissions, organization_id="sen-org", project_ids=["default"])
outsider = production_auth.Principal("sen-outsider", "Outsider", None, ["editor"], permissions, organization_id="sen-org", project_ids=["beta-sen"])
viewer = production_auth.Principal("sen-viewer", "Viewer", None, ["viewer"], ["view"], organization_id="sen-org", project_ids=["default"])

app.dependency_overrides[production_auth.current_principal] = lambda: analyst
case = ok(client.post("/cases", json={"id": "case-1", "title": "Pump"}), "analyst creates a case")
check(case["id"] == "case-1", "case created")
ok(client.post("/cases/case-1/tasks", json={"id": "task-1", "title": "Check stock"}), "analyst adds a task")
ok(client.post("/cases", json={"id": "case-1", "title": "Pump, renamed"}), "analyst updates own case")

# Reusing another project's object id is a conflict, for every write route.
for path, body in (
    ("/cases", {"id": "beta-row", "title": "hijack"}),
    ("/cases/case-1/evidence", {"id": "beta-row", "title": "hijack", "text": "x"}),
    ("/cases/case-1/tasks", {"id": "beta-row", "title": "hijack"}),
    ("/cases/case-1/findings", {"id": "beta-row", "title": "hijack", "summary": "x", "confidence": 0.5}),
):
    ok(client.post(path, json=body), f"{path} with a foreign id", 409)
# So is reusing a Sentinel id of another type: a task id cannot become a case.
ok(client.post("/cases", json={"id": "task-1", "title": "retype"}), "task id reused as case", 409)

with SessionLocal() as db:
    row = db.get(models.ObjectInstance, "beta-row")
    check(row.object_type_id == "beta-secret" and row.properties == {"salary": 250000}, f"beta's object untouched: {row.object_type_id} {row.properties}")
    check(db.get(models.ObjectInstance, "task-1").object_type_id == "sentinel_task", "task keeps its type")

# Writes need edit on the default project, where every Sentinel object lives.
app.dependency_overrides[production_auth.current_principal] = lambda: outsider
ok(client.post("/cases", json={"id": "case-2", "title": "x"}), "outsider cannot create a case", 403)
ok(client.post("/cases/case-1/tasks", json={"id": "task-2", "title": "x"}), "outsider cannot add to a case", 403)
app.dependency_overrides[production_auth.current_principal] = lambda: viewer
ok(client.post("/cases", json={"id": "case-3", "title": "x"}), "viewer cannot create a case", 403)

# A case that does not exist (or is not visible) reads as missing.
app.dependency_overrides[production_auth.current_principal] = lambda: analyst
ok(client.post("/cases/no-such-case/tasks", json={"id": "task-3", "title": "x"}), "missing case", 404)

print(f"test_sentinel_write_scope: {passed} checks passed")
