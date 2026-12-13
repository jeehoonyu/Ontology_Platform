"""Validating one project's ontology reads only that project.

`GET /ontology/validate?project_id=...` read object types, link types, pipelines and the
rest through the project, but actions, agents, logic functions, eval suites and legacy
automations across every project. So validating alpha listed beta's agents and logic by id,
counted them in its summary, and failed them: they were checked against alpha's object
types, which they never name. A caller who could see only alpha learned beta's resource ids
and what they reference, and alpha's report was FAIL for something alpha could not fix.

Run from the repository root:  python oms/test_ontology_validate_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'validate_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.runtime import validate_ontology_integrity  # noqa: E402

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


ok(client.post("/tenancy/organizations", json={"id": "vs-org", "display_name": "Validate Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "vs-org", "display_name": project_id}),
       f"project {project_id}", 201)


def object_type(pid, oid):
    return models.ObjectType(id=oid, project_id=pid, display_name=oid, properties={"name": {"type": "string"}},
                             created_at=1, updated_at=1)


def agent(pid, aid, object_types, actions=(), endpoint=None):
    return models.AgentDefinition(id=aid, project_id=pid, display_name=aid, description="",
                                  allowed_object_types=list(object_types), allowed_actions=list(actions),
                                  model_endpoint_id=endpoint, approval_required=True, created_at=1, updated_at=1)


with SessionLocal() as db:
    db.add_all([
        object_type("alpha", "alpha-asset"),
        object_type("beta", "beta-secret-type"),
        models.ActionType(id="beta-secret-action", project_id="beta", display_name="Beta action",
                          parameters={}, rules={}),
        models.ModelEndpoint(id="beta-endpoint", project_id="beta", display_name="Beta model", provider="local",
                             model_name="m", purpose="chat", policy={}, status="ACTIVE", created_at=1, updated_at=1),
        agent("alpha", "alpha-agent", ["alpha-asset"]),
        agent("beta", "beta-secret-agent", ["beta-secret-type"], ["beta-secret-action"], "beta-endpoint"),
        # Alpha's agent naming beta's endpoint: running it is refused with a 409, so the
        # report must call it broken rather than sound.
        agent("alpha", "alpha-borrower", ["alpha-asset"], endpoint="beta-endpoint"),
        models.LogicFunction(id="beta-secret-logic", project_id="beta", display_name="Beta logic",
                             blocks=[{"type": "retrieve_context", "object_types": ["beta-secret-type"]},
                                     {"type": "propose_action", "action_type_id": "beta-secret-action"}],
                             input_schema={}, output_schema={}, approval_required=True, created_at=1, updated_at=1),
        models.EvalSuite(id="beta-secret-suite", project_id="beta", display_name="Beta suite",
                         target_agent_id="beta-secret-agent", cases=[], criteria={}, created_at=1, updated_at=1),
        models.AutomationDefinition(id="beta-secret-automation", display_name="Beta automation",
                                    trigger={}, condition={"type": "object_count", "object_type_id": "beta-secret-type"},
                                    effect={"type": "request_approval", "action_type_id": "beta-secret-action"},
                                    enabled=True, created_at=1, updated_at=1),
    ])
    db.commit()

ALPHA = production_auth.Principal("alpha-reader", "Alpha", None, ["viewer"], ["view"],
                                  organization_id="vs-org", project_ids=["alpha"])
BETA = production_auth.Principal("beta-reader", "Beta", None, ["viewer"], ["view"],
                                 organization_id="vs-org", project_ids=["beta"])

use(ALPHA)
try:
    report = ok(client.get("/ontology/validate", params={"project_id": "alpha"}), "alpha's reader validates alpha")
    text = repr(report)
    for secret in ("beta-secret-agent", "beta-secret-logic", "beta-secret-suite", "beta-secret-automation",
                   "beta-secret-type", "beta-secret-action"):
        check(secret not in text, f"alpha's report does not name {secret}", text[:800])
    checked = report["summary"]["checked"]
    check(checked["agents"] == 2, "alpha's summary counts alpha's two agents only", checked)
    check(checked["logic_functions"] == 0 and checked["eval_suites"] == 0 and checked["automations"] == 0,
          "and no logic, suites or automations, which are all beta's", checked)
    check(checked["action_types"] == 0, "and none of beta's action types", checked)
    codes = {(issue["code"], issue["resource_id"]) for issue in report["issues"]}
    check(codes == {("agent_missing_model_endpoint", "alpha-borrower")},
          "the one error is alpha's agent using an endpoint it may not run with", codes)
    message = next(issue["message"] for issue in report["issues"])
    check("this agent's project" in message, "the message says the endpoint is not in the agent's project", message)
    check(report["status"] == "FAIL", "and that makes alpha's report fail, as it should", report["status"])

    ok(client.get("/ontology/validate", params={"project_id": "beta"}), "alpha's reader cannot validate beta", 403)
finally:
    use(None)

use(BETA)
try:
    report = ok(client.get("/ontology/validate", params={"project_id": "beta"}), "beta's reader validates beta")
    check(report["issues"] == [], "beta's resources are sound when checked against beta's own types",
          report["issues"])
    check(report["status"] == "PASS", "beta's report passes", report["status"])
    checked = report["summary"]["checked"]
    check(checked["agents"] == 1 and checked["logic_functions"] == 1 and checked["eval_suites"] == 1,
          "beta's summary counts beta's agent, logic and suite", checked)
    check(checked["automations"] == 1, "a legacy automation counts in the project its references name", checked)
    check("alpha-borrower" not in repr(report), "beta's report does not name alpha's agent", None)
finally:
    use(None)

# Without a project the sweep still covers everything, for an operator's whole-instance check.
with SessionLocal() as db:
    whole = validate_ontology_integrity(db)
    check(whole["summary"]["checked"]["agents"] == 3, "an unscoped validation still sees every agent",
          whole["summary"]["checked"])
    check(whole["summary"]["checked"]["automations"] == 1, "and every legacy automation", whole["summary"]["checked"])
    check(any(issue["resource_id"] == "alpha-borrower" for issue in whole["issues"]),
          "and still reports the endpoint that crosses projects", whole["issues"])

print(f"Ontology validation project scope verified: {passed} checks.")
