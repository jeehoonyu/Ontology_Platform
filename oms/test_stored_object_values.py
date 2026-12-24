"""Two places that stored a copy of an object's values no longer hand the values back (R16).

PLAN_MIDTERM_2026-12-24 P9. The property-masking audit counts 18 route handlers that read
objects and never consult the mask. Read one by one, 16 return no property value. The other
two returned values that another code path had stored earlier:

- an incident's `linked_objects`, which a runbook step can fill with a whole query result
  (`"$objects.objects"`), served by every incident route;
- a partitioned industrial decision's checkpoint in its job payload, whose findings each hold
  the scored object, served by every job read.

An incident now keeps only the reference keys of each linked object, on write and on read
(for rows stored before), and a job read shows each checkpoint finding's object by its ids.

  python oms/test_stored_object_values.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stored_object_values.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ops_control, platform_runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0
SECRET = "salary-91000"


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


client = TestClient(app)
with SessionLocal() as db:
    db.add(models.ObjectType(id="employee", display_name="Employee", description="", project_id="default", created_at=0, updated_at=0,
                             properties={"name": {"type": "string"}, "pay": {"type": "string", "sensitive": True}}))
    db.add(models.ObjectInstance(id="emp_1", project_id="default", object_type_id="employee",
                                 properties={"name": "Ada", "pay": SECRET}, created_at=0, updated_at=0))
    db.commit()

# --- 1. Incidents keep references, not copies ---------------------------------------------------------

whole = {"id": "emp_1", "object_type_id": "employee", "properties": {"name": "Ada", "pay": SECRET}, "is_active": True}
incident = ok(client.post("/ops/incidents", json={"id": "inc_1", "display_name": "Pay review", "linked_objects": [whole]}),
              "an incident linked with a whole object")
check(incident["linked_objects"] == [{"object_type_id": "employee", "id": "emp_1"}],
      "R16: it keeps the reference and drops the values", incident["linked_objects"])
check(SECRET not in str(incident), "no value of the object appears in the incident")
with SessionLocal() as db:
    stored = db.get(ops_control.Incident, "inc_1")
    check(SECRET not in str(stored.linked_objects) and SECRET not in str(stored.timeline), "nor is it stored", stored.linked_objects)
    # An incident stored before this change, with the copy in it.
    stored.linked_objects = [whole, {"object_type_id": "employee", "object_id": "emp_1", "relationship": "subject"}]
    db.commit()
read = ok(client.get("/ops/incidents/inc_1"), "read an incident stored with a copy")
check(read["linked_objects"] == [{"object_type_id": "employee", "id": "emp_1"},
                                 {"object_type_id": "employee", "object_id": "emp_1", "relationship": "subject"}],
      "an incident stored earlier is read as references", read["linked_objects"])
listed = ok(client.get("/ops/incidents"), "list incidents")
check(SECRET not in str(listed), "and the list carries no value either")

# --- 2. A job's decision checkpoint names objects, without their values ----------------------------

finding = {"object_id": "emp_1", "band": "high", "score": 0.9,
           "object": {"id": "emp_1", "object_type_id": "employee", "project_id": "default", "properties": {"name": "Ada", "pay": SECRET}}}
with SessionLocal() as db:
    db.add(platform_runtime.PlatformJob(
        id="job_1", project_id="default", job_type="industrial.asset_reliability", status="QUEUED", actor="t",
        payload={"industrial_decision_checkpoint": {"evaluated": 1, "total": 2, "band_counts": {"high": 1},
                                                    "high_risk_findings": [finding], "representative_findings": [finding]}},
        result={}, created_at=0, updated_at=0))
    db.commit()
job = ok(client.get("/jobs/job_1"), "read the job")
checkpoint = job["payload"]["industrial_decision_checkpoint"]
check(checkpoint["evaluated"] == 1 and checkpoint["band_counts"] == {"high": 1}, "the checkpoint's progress is still shown", checkpoint)
check(checkpoint["high_risk_findings"][0] == {"object_id": "emp_1", "band": "high", "score": 0.9,
                                              "object": {"id": "emp_1", "object_type_id": "employee", "project_id": "default"}},
      "R16: each finding names its object without the object's values", checkpoint["high_risk_findings"])
check(SECRET not in str(job) and SECRET not in str(ok(client.get("/jobs"), "list jobs")), "no job read carries the value")
with SessionLocal() as db:
    check(SECRET in str(db.get(platform_runtime.PlatformJob, "job_1").payload),
          "while the stored checkpoint keeps what a resumed worker needs")

print(f"stored object values: {passed} checks passed")
