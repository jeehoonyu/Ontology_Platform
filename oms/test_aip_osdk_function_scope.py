"""The AIP OSDK generator and agent function tools keep to the caller's projects.

`POST /osdk/generate` described every object type in the instance, whoever asked,
and emitted code that does not compile when a display name or property name has a
space or a keyword in it ("interface Alpha bond {", "class: str = None");
and an agent's function tool could name a function bound to another project's
object type, which neither the tool configuration nor the run checked. Each case
below failed before the change.

Run from the repository root:  python oms/test_aip_osdk_function_scope.py
"""
import os
import re
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'aip_osdk_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import aip_agents, models, models_action, production_auth  # noqa: E402
from app import ontology_functions  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "aip-org", "display_name": "AIP Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "aip-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p, coupon in (("alpha", 5), ("beta", 9)):
        db.add(models.ObjectType(id=f"{p}_bond", project_id=p, display_name=f"{p} bond", description="",
                                 properties={"coupon": {"type": "number"}}, created_at=1, updated_at=1))
        db.add(models.ObjectInstance(id=f"{p}_bond_1", project_id=p, object_type_id=f"{p}_bond",
                                     properties={"coupon": coupon}, created_at=1, updated_at=1))
        db.add(ontology_functions.OntologyFunction(
            id=f"{p}_coupon_total", display_name=f"{p} coupon total", kind="compute", input_schema={},
            object_type_id=f"{p}_bond", expression={"type": "aggregate", "op": "sum", "field": "coupon"},
            created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(
        id="shared_count", display_name="shared count", kind="compute", input_schema={}, object_type_id=None,
        expression={"type": "aggregate", "op": "count"}, created_at=1, updated_at=1))
    db.add(models.ObjectType(id="alpha_position", project_id="alpha", display_name="Bond position (2026)", description="",
                             properties={"first name": {"type": "string"}, "class": {"type": "string"},
                                         "2x-leverage": {"type": "number"}}, created_at=1, updated_at=1))
    db.add(models.AgentDefinition(id="alpha_agent", project_id="alpha", display_name="Alpha agent", description="",
                                  allowed_object_types=[], allowed_actions=[], approval_required=True,
                                  created_at=1, updated_at=1))
    db.commit()

# The local administrator (every project) still gets every type.
everything = ok(client.post("/osdk/generate", json={}), "admin generates the OSDK")
check(sorted(d["name"] for d in everything["sdk"]) == ["AlphaBond", "BetaBond", "BondPosition2026"],
      "an unscoped caller still sees both projects' types", everything)

ALPHA = production_auth.Principal("alpha-builder", "Alpha builder", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="aip-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    # OSDK generator
    mine = ok(client.post("/osdk/generate", json={}), "alpha generates the OSDK")
    check(sorted(d["name"] for d in mine["sdk"]) == ["AlphaBond", "BondPosition2026"]
          and "beta" not in str(mine["sdk"]).lower(), "only alpha's types are described", mine)

    # The generated code is valid: Python compiles, and every TypeScript name is an identifier.
    ts_name = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
    for descriptor in mine["sdk"]:
        compile(descriptor["python_dataclass"], descriptor["name"], "exec")
        lines = descriptor["typescript_interface"].splitlines()
        check(lines[0] == f"interface {descriptor['name']} {{" and lines[-1] == "}", "a TypeScript interface", lines)
        fields = [line.strip().split(":")[0] for line in lines[1:-1]]
        check(all(ts_name.match(field) for field in fields), "TypeScript field names are identifiers", fields)
        passed += 1
    position = next(d for d in mine["sdk"] if d["name"] == "BondPosition2026")
    check({"first_name: str = None", "class_: str = None", "_2x_leverage: float = None"}
          <= {line.strip() for line in position["python_dataclass"].splitlines()}, "awkward names become valid fields",
          position["python_dataclass"])
    hidden = client.post("/osdk/generate", json={"object_type_ids": ["beta_bond"]})
    missing = client.post("/osdk/generate", json={"object_type_ids": ["no_such_type"]})
    check(hidden.status_code == missing.status_code == 404, "asking for beta's type is 404", hidden.text)
    check(hidden.json()["detail"] == "ObjectType(s) not found: ['beta_bond']", "beta's type reads like a missing one",
          (hidden.text, missing.text))
    ok(client.post("/osdk/generate", json={"object_type_ids": ["alpha_bond", "beta_bond"]}),
       "a request mixing alpha's and beta's types", 404)
    check(len(ok(client.post("/osdk/generate", json={"object_type_ids": ["alpha_bond"]}), "alpha's own type")["sdk"]) == 1,
          "alpha's own type by id")

    # Agent function tools, when configured
    ok(client.put("/aip/agents/alpha_agent/tools", json={"tools": [
        {"name": "beta_total", "type": "function", "function_id": "beta_coupon_total"}]}),
       "configuring a function bound to beta's type", 403)
    ok(client.put("/aip/agents/alpha_agent/tools", json={"tools": [
        {"name": "ghost", "type": "function", "function_id": "no_such_function"}]}),
       "configuring a function that does not exist", 404)
    ok(client.put("/aip/agents/alpha_agent/tools", json={"tools": [
        {"name": "alpha_total", "type": "function", "function_id": "alpha_coupon_total"},
        {"name": "shared", "type": "function", "function_id": "shared_count"}]}),
       "configuring alpha's function and an unbound one")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

# Agent function tools, when run.
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    run = ok(client.post("/aip/agents/alpha_agent/invoke", json={
        "prompt": "totals", "select": ["alpha_total", "shared"]}), "invoke alpha's agent")
    outputs = {call.get("tool") or call.get("name"): call.get("output") for call in run["tool_calls"]}
    check(outputs.get("alpha_total", {}).get("output") == 5, "alpha's function totals alpha's coupon", outputs)
    check(outputs.get("shared", {}).get("output") == 0, "an unbound function is still allowed and reads no objects", outputs)

    # A configuration saved before this check, naming beta's function, is refused when invoked.
    with SessionLocal() as db:
        cfg = db.get(aip_agents.AgentToolConfig, "alpha_agent")
        cfg.tools = [*cfg.tools, {"name": "beta_total", "type": "function", "function_id": "beta_coupon_total"}]
        db.commit()
        runs_before = db.query(aip_agents.AgentToolRun).count()
    ok(client.post("/aip/agents/alpha_agent/invoke", json={"prompt": "totals", "select": ["beta_total"]}),
       "invoking a stored tool that names beta's function", 403)
    with SessionLocal() as db:
        check(db.query(aip_agents.AgentToolRun).count() == runs_before, "no run was recorded")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    actors = {row.actor for row in db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type == "osdk.generated").all()}
check("alpha-builder" in actors, "the OSDK audit event names the caller", actors)

print(f"AIP OSDK AND FUNCTION SCOPE verified: {passed} assertions passed.")
