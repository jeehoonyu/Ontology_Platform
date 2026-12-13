"""Workshop modules, logic functions and agents check the types they reference in batches.

Creating a Workshop module, a logic function, an agent definition or an agent's tool
configuration read each object type, action type and function it names with its own query.
Each kind is now read in batches of 500, and the same reference is refused as before, with
the same status: object types first, then action types, each in the order each check
walked them. Measured as the number of statements, and checked against the rows written here.

Run from the repository root:  python oms/test_reference_check_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'reference_check_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app.ontology_functions import OntologyFunction  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
CEILING = 1_100
STATEMENT_CEILING = 30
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


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:300]}")
    return response.json() if response.content else {}


client.post("/tenancy/organizations", json={"id": "ref-org", "display_name": "Ref Org"})
client.post("/tenancy/projects", json={"id": "other", "organization_id": "ref-org", "display_name": "Other"})
ok(client.post("/apps/workshop", json={"id": "warmup", "display_name": "Warm up"}), "workshop tables exist")
types = [f"type_{i:05d}" for i in range(CORPUS)]
actions = [f"action_{i:05d}" for i in range(CORPUS)]
functions = [f"function_{i:05d}" for i in range(CORPUS)]
with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": "default", "display_name": type_id, "description": None, "properties": {}, "created_at": 1, "updated_at": 1}
        for type_id in types] + [
        {"id": "foreign_type", "project_id": "other", "display_name": "F", "description": None, "properties": {}, "created_at": 1, "updated_at": 1},
        {"id": "managed_foreign", "project_id": "default", "display_name": "M", "description": None,
         "properties": {"__manager": {"project_id": "other"}}, "created_at": 1, "updated_at": 1}])
    db.execute(models.ActionType.__table__.insert(), [
        {"id": action_id, "project_id": "default", "display_name": action_id, "description": None, "parameters": {}, "rules": {}}
        for action_id in actions] + [
        {"id": "foreign_action", "project_id": "other", "display_name": "F", "description": None, "parameters": {}, "rules": {}}])
    db.execute(OntologyFunction.__table__.insert(), [
        {"id": function_id, "display_name": function_id, "description": None, "kind": "query", "input_schema": {},
         "object_type_id": types[index], "expression": {}, "created_at": 1, "updated_at": 1}
        for index, function_id in enumerate(functions)] + [
        {"id": "foreign_function", "display_name": "F", "description": None, "kind": "query", "input_schema": {},
         "object_type_id": "foreign_type", "expression": {}, "created_at": 1, "updated_at": 1}])
    db.commit()


def measured(label, call, expect=200):
    with StatementCount() as statements:
        body = ok(call(), label, expect)
    check(statements.count <= STATEMENT_CEILING, f"statements: {label}", statements.count)
    return body


def refused(label, call, expect, named):
    body = ok(call(), label, expect)
    check(named in str(body.get("detail")), f"{label} names {named}", body)


# ---- Workshop module: a widget per object type and action type, a variable per type. ----
widgets = [{"type": "table", "title": f"W{i}", "object_type_id": types[i], "action_type_id": actions[i]} for i in range(CORPUS)]
variables = {f"v{i}": {"object_type_id": types[i]} for i in range(CORPUS)}
made = measured("workshop module", lambda: client.post("/apps/workshop", json={"id": "big", "display_name": "Big", "widgets": widgets, "variables": variables}))
check(len(made["widgets"]) == CORPUS and made["widgets"][-1]["action_type_id"] == actions[-1], "widgets kept")
refused("workshop missing type", lambda: client.post("/apps/workshop", json={"id": "bad1", "display_name": "B", "widgets": widgets + [{"type": "t", "title": "x", "object_type_id": "missing_type"}]}), 422, "missing_type")
refused("workshop foreign type", lambda: client.post("/apps/workshop", json={"id": "bad2", "display_name": "B", "widgets": widgets + [{"type": "t", "title": "x", "object_type_id": "foreign_type"}]}), 403, "foreign_type")
refused("workshop type owned by manager", lambda: client.post("/apps/workshop", json={"id": "bad3", "display_name": "B", "variables": {"v": {"object_type_id": "managed_foreign"}}}), 403, "managed_foreign")
refused("workshop missing action", lambda: client.post("/apps/workshop", json={"id": "bad4", "display_name": "B", "widgets": widgets + [{"type": "t", "title": "x", "action_type_id": "missing_action"}]}), 422, "missing_action")
refused("workshop foreign action", lambda: client.post("/apps/workshop", json={"id": "bad5", "display_name": "B", "widgets": widgets + [{"type": "t", "title": "x", "action_type_id": "foreign_action"}]}), 403, "foreign_action")
refused("workshop type checked before action", lambda: client.post("/apps/workshop", json={"id": "bad6", "display_name": "B", "widgets": [{"type": "t", "title": "x", "object_type_id": "missing_type", "action_type_id": "missing_action"}]}), 422, "missing_type")

# ---- Logic function: nested blocks naming every type and action. ----
blocks = [{"kind": "query", "params": {"object_type_id": types[i]}, "then": [{"action_type_id": actions[i]}]} for i in range(CORPUS)]
made = measured("logic function", lambda: client.post("/logic-functions", json={"id": "logic_big", "display_name": "Logic", "blocks": blocks}))
check(made["blocks"] == blocks, "blocks kept")
refused("logic missing type", lambda: client.post("/logic-functions", json={"id": "logic_bad1", "display_name": "L", "blocks": blocks + [{"object_type_id": "missing_type"}]}), 404, "missing_type")
refused("logic foreign type", lambda: client.post("/logic-functions", json={"id": "logic_bad2", "display_name": "L", "blocks": blocks + [{"object_type_id": "foreign_type"}]}), 403, "foreign_type")
refused("logic missing action", lambda: client.post("/logic-functions", json={"id": "logic_bad3", "display_name": "L", "blocks": blocks + [{"x": [{"action_type_id": "missing_action"}]}]}), 404, "missing_action")
refused("logic foreign action", lambda: client.post("/logic-functions", json={"id": "logic_bad4", "display_name": "L", "blocks": blocks + [{"action_type_id": "foreign_action"}]}), 403, "foreign_action")

# ---- Agent definition allowing every type and action. ----
made = measured("agent", lambda: client.post("/agents", json={"id": "agent_big", "display_name": "Agent", "allowed_object_types": types, "allowed_actions": actions}))
check(made["allowed_object_types"] == types and made["allowed_actions"] == actions, "agent lists kept")
refused("agent missing type", lambda: client.post("/agents", json={"id": "agent_bad1", "display_name": "A", "allowed_object_types": types + ["missing_type", "foreign_type"]}), 404, "missing_type")
refused("agent foreign type", lambda: client.post("/agents", json={"id": "agent_bad2", "display_name": "A", "allowed_object_types": types + ["foreign_type", "missing_type"]}), 403, "another project")
refused("agent missing action", lambda: client.post("/agents", json={"id": "agent_bad3", "display_name": "A", "allowed_actions": actions + ["missing_action"]}), 404, "missing_action")
refused("agent foreign action", lambda: client.post("/agents", json={"id": "agent_bad4", "display_name": "A", "allowed_actions": actions + ["foreign_action"]}), 403, "another project")

# ---- The agent's tools: one per type, action and function, and retrieval over every type. ----
tools = ([{"name": f"q{i}", "type": "object_query", "object_type_id": types[i]} for i in range(CORPUS)]
         + [{"name": f"a{i}", "type": "action", "action_type_id": actions[i]} for i in range(CORPUS)]
         + [{"name": f"f{i}", "type": "function", "function_id": functions[i]} for i in range(CORPUS)])
made = measured("agent tools", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools, "retrieval": {"ontology": types}}))
check(len(made["tools"]) == 3 * CORPUS, "tools kept", len(made["tools"]))
refused("tool missing action", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools + [{"name": "x", "type": "action", "action_type_id": "missing_action"}]}), 404, "missing_action")
refused("tool foreign action", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools + [{"name": "x", "type": "action", "action_type_id": "foreign_action"}]}), 403, "another project")
refused("tool missing function", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools + [{"name": "x", "type": "function", "function_id": "missing_function"}]}), 404, "missing_function")
refused("tool function on a foreign type", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools + [{"name": "x", "type": "function", "function_id": "foreign_function"}]}), 403, "another project")
refused("retrieval over a missing type", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": tools, "retrieval": {"ontology": types + ["missing_type"]}}), 404, "missing_type")
refused("tool action before a later missing function", lambda: client.put("/aip/agents/agent_big/tools", json={"tools": [{"name": "x", "type": "action", "action_type_id": "foreign_action"}, {"name": "y", "type": "function", "function_id": "missing_function"}]}), 403, "another project")
with SessionLocal() as db:
    check(db.get(models.AgentDefinition, "agent_bad1") is None and db.get(models.LogicFunction, "logic_bad1") is None, "refused rows not saved")

print(f"reference check bounds: {passed} checks passed")
tmpdir.cleanup()
