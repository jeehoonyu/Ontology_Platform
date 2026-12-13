"""Ontology functions keep to the project of the object type they are bound to.

A function records no project of its own; one bound to an object type lives in that type's
project, and an unbound one is shared. The agent tool configuration, Workshop and the OSDK
generator already read it that way. `/ontology-functions` did not: anyone holding `execute`
anywhere could list every project's functions, read one by id, bind a new function to
another project's object type, and run it over that project's objects. A run also counted
rows of the type recorded in other projects. Each case below failed before the change.

Run from the repository root:  python oms/test_ontology_function_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'function_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, ontology_functions, production_auth  # noqa: E402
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
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


ok(client.post("/tenancy/organizations", json={"id": "fn-org", "display_name": "Function Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "fn-org", "display_name": project_id}),
       f"project {project_id}", 201)
ok(client.put("/tenancy/projects/beta/members/alpha-editor", json={"principal_id": "alpha-editor", "role": "viewer"}),
   "alpha's editor may only view beta")

with SessionLocal() as db:
    for pid, oid in (("alpha", "alpha-orders"), ("beta", "beta-payroll")):
        db.add(models.ObjectType(id=oid, project_id=pid, display_name=oid,
                                 properties={"amount": {"type": "number"}}, created_at=1, updated_at=1))
    for index, amount in enumerate((10, 20, 30)):
        db.add(models.ObjectInstance(id=f"beta-pay-{index}", project_id="beta", object_type_id="beta-payroll",
                                     properties={"amount": amount}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="alpha-order-0", project_id="alpha", object_type_id="alpha-orders",
                                 properties={"amount": 5}, created_at=1, updated_at=1))
    # A row of beta's type recorded in alpha: it does not belong in beta's totals.
    db.add(models.ObjectInstance(id="stray", project_id="alpha", object_type_id="beta-payroll",
                                 properties={"amount": 1000}, created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(id="beta-total", display_name="Payroll total", kind="compute",
                                               object_type_id="beta-payroll",
                                               expression={"type": "aggregate", "op": "sum", "field": "amount"},
                                               input_schema={}, created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(id="shared-helper", display_name="Shared", kind="compute",
                                               object_type_id=None, expression={"op": "count"},
                                               input_schema={}, created_at=2, updated_at=2))
    db.commit()

ALPHA = production_auth.Principal("alpha-editor", "Alpha", None, ["administrator"], ["view", "edit", "execute"],
                                  organization_id="fn-org", project_ids=["alpha"])
BETA = production_auth.Principal("beta-runner", "Beta", None, ["administrator"], ["view", "edit", "execute"],
                                 organization_id="fn-org", project_ids=["beta"])
OUTSIDER = production_auth.Principal("outsider", "Outsider", None, ["administrator"], ["view", "edit", "execute"],
                                     organization_id="fn-org", project_ids=["gamma"])

use(ALPHA)
try:
    made = ok(client.post("/ontology-functions", json={"id": "alpha-count", "display_name": "Orders",
                                                       "kind": "compute", "object_type_id": "alpha-orders",
                                                       "expression": {"op": "count"}}),
              "alpha's editor binds a function to alpha's type", 201)
    check(made["object_type_id"] == "alpha-orders", "the function is bound", made)
    with SessionLocal() as db:
        actor = db.query(models_action.AuditLog).filter(models_action.AuditLog.subject_id == "alpha-count").one().actor
    check(actor == "alpha-editor", "the creation records who made it, not 'system'", actor)

    ok(client.post("/ontology-functions", json={"id": "spy", "display_name": "Spy", "kind": "compute",
                                                "object_type_id": "beta-payroll",
                                                "expression": {"type": "aggregate", "op": "sum", "field": "amount"}}),
       "binding a function to beta's type needs edit in beta", 403)
    ok(client.post("/ontology-functions", json={"id": "ghost", "display_name": "Ghost", "kind": "compute",
                                                "object_type_id": "nowhere"}),
       "binding to a missing type is still a 404", 404)

    listed = {row["id"] for row in ok(client.get("/ontology-functions"), "alpha lists functions")}
    check("alpha-count" in listed and "shared-helper" in listed, "alpha sees its own and the shared function", listed)
    check("beta-total" in listed, "and beta's, since it may view beta", listed)
finally:
    use(None)

use(OUTSIDER)
try:
    listed = {row["id"] for row in ok(client.get("/ontology-functions"), "an outsider lists functions")}
    check(listed == {"shared-helper"}, "someone in neither project sees only the shared function", listed)
    ok(client.get("/ontology-functions/beta-total"), "an outsider cannot read beta's function", 403)
    ok(client.post("/ontology-functions/beta-total/run", json={"inputs": {}}),
       "an outsider cannot run beta's function over beta's payroll", 403)
    ok(client.get("/ontology-functions", params={"object_type_id": "beta-payroll"}),
       "nor list functions by beta's type", 403)
    with SessionLocal() as db:
        runs = db.query(ontology_functions.OntologyFunctionRun).filter(
            ontology_functions.OntologyFunctionRun.function_id == "beta-total").count()
    check(runs == 0, "the refused run left no run record", runs)
    shared = ok(client.post("/ontology-functions/shared-helper/run", json={"inputs": {}}),
                "the shared function still runs for anyone with execute", 201)
    check(shared["function_id"] == "shared-helper", "and it is the shared function's run", shared)
finally:
    use(None)

use(ALPHA)
try:
    # alpha-editor is a viewer of beta: reading the definition is fine, running it is not.
    got = ok(client.get("/ontology-functions/beta-total"), "a viewer of beta reads beta's function")
    check(got["id"] == "beta-total", "the definition is returned", got)
    ok(client.post("/ontology-functions/beta-total/run", json={"inputs": {}}),
       "a viewer of beta cannot run beta's function", 403)
finally:
    use(None)

use(BETA)
try:
    run = ok(client.post("/ontology-functions/beta-total/run", json={"inputs": {}}), "beta runs its own function", 201)
    check(run["output"]["output"] == 60, "the total is beta's rows only, not the stray row recorded in alpha",
          run["output"])
    check(run["output"]["rows_considered"] == 3, "three rows considered", run["output"])
finally:
    use(None)

print(f"Ontology function project scope verified: {passed} checks.")
