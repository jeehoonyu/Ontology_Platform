"""A runbook's object query shows a caller only what they may see.

`POST /ops/runbooks/{id}/execute` ran each `query_objects` step and returned the matching
objects with every property value, and stored them in the execution. A caller with `execute`
but without `view_sensitive` read salaries and names that every object read masks for them,
and a step filtering on a masked property told them by its count what the value was. Now the
returned and stored objects show each masked property as `***`, a query step that filters on
one is refused with 403 before anything runs, and a runbook run with no caller (a logic block)
keeps the mask for nobody in particular. Later steps still resolve against the real values.

Run from the repository root:  python oms/test_runbook_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'runbook_masking.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, ops_control, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("rb-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="rb-org", project_ids=["*"])
OPERATOR = production_auth.Principal("rb-operator", "Operator", None, ["operator"], ["view", "edit", "execute"],
                                     organization_id="rb-org", project_ids=["alpha"])
CLEARED = production_auth.Principal("rb-cleared", "Cleared", None, ["operator"],
                                    ["view", "edit", "execute", "view_sensitive"],
                                    organization_id="rb-org", project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": "rb-org", "display_name": "Runbook Org"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "rb-org", "display_name": "alpha"}),
   "project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string", "sensitive": True}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"name": "Ana Secret", "team": "ops", "salary": 123456},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p2", project_id="alpha", object_type_id="person",
                                 properties={"name": "Bo Hidden", "team": "ops", "salary": 98765},
                                 created_at=1, updated_at=1))
    db.commit()

ok(client.post("/ops/runbooks", json={
    "id": "by-team", "project_id": "alpha", "display_name": "By team",
    "steps": [{"type": "query_objects", "object_type_id": "person", "filters": {"team": "ops"}, "output": "objects"},
              {"type": "create_notification", "title": "$objects.count", "output": "note"}],
}), "a runbook filtering on a plain property")
ok(client.post("/ops/runbooks", json={
    "id": "by-salary", "project_id": "alpha", "display_name": "By salary",
    "steps": [{"type": "query_objects", "object_type_id": "person",
               "filters": {"salary": {"gte": 100000}}, "output": "objects"}],
}), "a runbook filtering on a masked property")
ok(client.post("/ops/runbooks", json={
    "id": "by-input", "project_id": "alpha", "display_name": "By input",
    "steps": [{"type": "query_objects", "object_type_id": "$type", "filters": "$filters", "output": "objects"}],
}), "a runbook whose filter comes from its inputs")


def secrets_in(payload):
    text = repr(payload)
    return [secret for secret in ("Ana Secret", "Bo Hidden", "123456", "98765") if secret in text]


# --- an operator without view_sensitive -----------------------------------------------------
use(OPERATOR)
run = ok(client.post("/ops/runbooks/by-team/execute", json={}), "the operator runs the team runbook")
check(run["status"] == "SUCCESS", "the run succeeds", run)
objects = run["step_results"][0]["result"]["objects"]
check(len(objects) == 2, "both people match", objects)
check(all(obj["properties"]["salary"] == "***" and obj["properties"]["name"] == "***" for obj in objects),
      "sensitive values read masked", objects)
check(all(obj["properties"]["team"] == "ops" for obj in objects), "plain values stay", objects)
check(not secrets_in(run), "no sensitive value anywhere in the response", secrets_in(run))
with SessionLocal() as db:
    stored = db.get(ops_control.RunbookExecution, run["id"]).step_results
check(not secrets_in(stored), "the stored execution holds no sensitive value", secrets_in(stored))

ok(client.post("/ops/runbooks/by-salary/execute", json={}), "a filter on a masked property is refused", 403)
ok(client.post("/ops/runbooks/by-input/execute",
               json={"inputs": {"type": "person", "filters": {"salary": {"gte": 100000}}}}),
   "a masked filter passed through inputs is refused", 403)
ok(client.post("/ops/runbooks/by-input/execute", json={"inputs": {"type": "person", "filters": {"team": "ops"}}}),
   "a plain filter through inputs runs")
with SessionLocal() as db:
    count = db.query(ops_control.RunbookExecution).filter(ops_control.RunbookExecution.runbook_id == "by-salary").count()
check(count == 0, "a refused run leaves no execution", count)

# --- a cleared operator ------------------------------------------------------------------------
use(CLEARED)
run = ok(client.post("/ops/runbooks/by-salary/execute", json={}), "a cleared caller may filter on salary")
objects = run["step_results"][0]["result"]["objects"]
check([obj["id"] for obj in objects] == ["p1"], "only the high salary matches", objects)
check(objects[0]["properties"]["salary"] == 123456, "a cleared caller reads the value", objects)

# --- no caller (a logic block) --------------------------------------------------------------
with SessionLocal() as db:
    result = ops_control.execute_runbook_inline(db, runbook_id="by-team", project_id="alpha", actor="logic")
    db.commit()
check(result["status"] == "SUCCESS", "a run with no caller succeeds", result)
check(not secrets_in(result), "a run with no caller holds no sensitive value", secrets_in(result))
check(result["step_results"][1]["result"]["title"] == "2", "later steps still read the query's count",
      result["step_results"][1])

app.dependency_overrides.clear()
print(f"runbook masking: {passed} checks passed")
