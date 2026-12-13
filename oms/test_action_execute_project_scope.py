"""An ontology action reads and writes only inside its own project.

`POST /ontology/action-types/{id}/execute` checked the action's own mutations against its
project, but four paths around them did not:

* an `objectReference` parameter was checked with `db.get`, so the action confirmed
  whether an id existed in any project;
* an `object_param` submission criterion compared another project's object properties,
  answering pass or fail about data the caller cannot read;
* a function-backed action ran whatever LogicFunction its rules named, and expanded the
  mutations of whatever action that function proposed, from any project;
* a `create-object` arriving from a function or a proposed action was never checked, so
  it created an object of another project's type.

Run from the repository root:  python oms/test_action_execute_project_scope.py
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'action_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0
now = int(time.time())


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "act-org", "display_name": "Act Org"}), "org", 201)
for project_id in ("alpha-act", "beta-act"):
    ok(client.post("/tenancy/projects", json={
        "id": project_id, "organization_id": "act-org", "display_name": project_id,
    }), f"project {project_id}", 201)

props = {"status": {"type": "string"}, "salary": {"type": "number"}}


def fn(fid, project, action_ref):
    return models.LogicFunction(
        id=fid, project_id=project, display_name=fid, description="",
        blocks=[{"type": "propose_action", "action_type_id": action_ref, "parameters": {"target": "$target"}}],
        input_schema={}, output_schema={}, approval_required=False, created_at=now, updated_at=now)


ref = {"target": {"type": "objectReference", "required": True}}
with SessionLocal() as db:
    db.add_all([
        models.ObjectType(id="alpha-acct", project_id="alpha-act", display_name="A", description="", properties=props, created_at=now, updated_at=now),
        models.ObjectType(id="beta-acct", project_id="beta-act", display_name="B", description="", properties=props, created_at=now, updated_at=now),
        models.ObjectType(id="alpha-person", project_id="alpha-act", display_name="P", description="", properties=props, created_at=now, updated_at=now),
        models.ObjectType(id="beta-managed", project_id="default", display_name="M", description="", properties={**props, "__manager": {"project_id": "beta-act"}}, created_at=now, updated_at=now),
    ])
    db.flush()
    db.add_all([
        models.ObjectInstance(id="alpha-1", project_id="alpha-act", object_type_id="alpha-acct", properties={"status": "OPEN"}, lineage={}, created_at=now, updated_at=now),
        models.ObjectInstance(id="alpha-p", project_id="alpha-act", object_type_id="alpha-person", properties={"status": "here"}, lineage={}, created_at=now, updated_at=now),
        models.ObjectInstance(id="beta-1", project_id="beta-act", object_type_id="beta-acct", properties={"status": "OPEN", "salary": 250000}, lineage={}, created_at=now, updated_at=now),
        # Inline action: a reference check and a criterion on the referenced object.
        models.ActionType(id="alpha-touch", project_id="alpha-act", display_name="Touch", description="", parameters=ref, rules={
            "submission_criteria": [{"object_param": "target", "property": "salary", "op": "gt", "value": 100000, "message": "salary too low"}],
            "mutations": [],
        }),
        models.ActionType(id="alpha-typed-modify", project_id="alpha-act", display_name="Typed", description="", parameters=ref, rules={
            "mutations": [{"op": "modify-object", "object_type_id": "alpha-acct", "object_id": "$target", "set": {"status": "CLOSED"}}],
        }),
        models.ActionType(id="alpha-ref-only", project_id="alpha-act", display_name="Ref", description="", parameters=ref, rules={"mutations": []}),
        # Proposed actions: one creates an object of beta's type, one lives in beta.
        models.ActionType(id="alpha-spawn", project_id="alpha-act", display_name="Spawn", description="", parameters=ref, rules={
            "mutations": [{"op": "create-object", "object_type_id": "beta-acct", "object_id": "planted", "set": {"status": "PLANTED"}}],
        }),
        models.ActionType(id="alpha-spawn-managed", project_id="alpha-act", display_name="Spawn M", description="", parameters=ref, rules={
            "mutations": [{"op": "create-object", "object_type_id": "beta-managed", "object_id": "planted-m", "set": {"status": "PLANTED"}}],
        }),
        models.ActionType(id="alpha-spawn-own", project_id="alpha-act", display_name="Spawn own", description="", parameters=ref, rules={
            "mutations": [{"op": "create-object", "object_type_id": "alpha-acct", "object_id": "grown", "set": {"status": "NEW"}}],
        }),
        models.ActionType(id="beta-freeze", project_id="beta-act", display_name="Freeze", description="", parameters=ref, rules={
            "mutations": [{"op": "modify-object", "object_id": "$target", "set": {"status": "FROZEN"}}],
        }),
        fn("alpha-fn-spawn", "alpha-act", "alpha-spawn"),
        fn("alpha-fn-spawn-m", "alpha-act", "alpha-spawn-managed"),
        fn("alpha-fn-own", "alpha-act", "alpha-spawn-own"),
        fn("alpha-fn-beta-action", "alpha-act", "beta-freeze"),
        fn("beta-fn", "beta-act", "beta-freeze"),
    ])
    for aid, fid in (("alpha-via-spawn", "alpha-fn-spawn"), ("alpha-via-spawn-m", "alpha-fn-spawn-m"),
                     ("alpha-via-own", "alpha-fn-own"), ("alpha-via-beta-action", "alpha-fn-beta-action"),
                     ("alpha-via-beta-fn", "beta-fn")):
        db.add(models.ActionType(id=aid, project_id="alpha-act", display_name=aid, description="", parameters=ref, rules={"function_id": fid}))
    db.commit()

permissions = ["view", "edit", "execute", "deploy", "administer"]
alpha = production_auth.Principal("alpha-act-user", "Alpha", None, ["administrator"], permissions, organization_id="act-org", project_ids=["alpha-act"])
app.dependency_overrides[production_auth.current_principal] = lambda: alpha


def execute(action_id, target, expect, label):
    return ok(client.post(f"/ontology/action-types/{action_id}/execute", json={"parameters": {"target": target}}), label, expect)


# 1) A reference to another project's object reads as missing, the same as a ghost id.
own = execute("alpha-ref-only", "alpha-1", 200, "own reference")
foreign = execute("alpha-ref-only", "beta-1", 422, "foreign reference refused")
ghost = execute("alpha-ref-only", "ghost", 422, "missing reference refused")
check(str(foreign["detail"]).replace("beta-1", "X") == str(ghost["detail"]).replace("ghost", "X"),
      "foreign and missing ids give the same answer")

# 2) A criterion over the referenced object cannot read beta's salary: the reference
# itself is refused before the criterion runs, so no pass or fail comes back about it.
body = execute("alpha-touch", "beta-1", 422, "criterion over foreign object refused")
check("submission_criteria_failed" not in str(body), "no criterion verdict about a foreign object")

# 3) Function-backed actions: own function and own proposed action work; a function or a
# proposed action in another project is refused, and nothing of beta's changes.
grown = execute("alpha-via-own", "alpha-1", 200, "own function creates own object")
check("grown" in grown["mutated_object_ids"], "own create applied")
body = execute("alpha-via-beta-fn", "alpha-1", 409, "foreign function refused")
check("another project" in str(body.get("detail")), "foreign function says why")
# The function's own propose_action block already treats beta's action as missing.
body = execute("alpha-via-beta-action", "alpha-1", 422, "foreign proposed action refused")
check("not found" in str(body.get("detail")), "foreign proposed action reads as missing")

# 4) A create-object arriving through a proposed action cannot use another project's
# type, whether the type records its project in the column or in __manager.
for action_id, planted in (("alpha-via-spawn", "planted"), ("alpha-via-spawn-m", "planted-m")):
    body = execute(action_id, "alpha-1", 409, f"{action_id} create of foreign type refused")
    check("project boundary" in str(body.get("detail")), f"{action_id} says why")
    with SessionLocal() as db:
        check(db.get(models.ObjectInstance, planted) is None, f"{planted} not created")

# 5) A typed modify-object does not touch an object of another type with the id.
execute("alpha-typed-modify", "alpha-1", 200, "typed modify on its own type")
body = execute("alpha-typed-modify", "alpha-p", 409, "typed modify on another type refused")
check("is not a" in str(body.get("detail")), "typed modify says why")

with SessionLocal() as db:
    check(db.get(models.ObjectInstance, "alpha-p").properties == {"status": "here"}, "other-type object untouched")
    beta_row = db.get(models.ObjectInstance, "beta-1")
    check(beta_row.properties.get("status") == "OPEN", "beta's object unchanged")

print(f"test_action_execute_project_scope: {passed} checks passed")
