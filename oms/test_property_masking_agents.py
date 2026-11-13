"""R16 of GOAL_REPAIR, step 5: what agents, logic, MCP and the model gateway read is masked too.

An agent reads objects for the person who invokes it, and so does a logic function, an MCP tool
and the model gateway; none of them asked whether that person may read a masked property. A
viewer read the salary from an agent's context pack, an operator from what an agent's tool
returned, and anyone from what a cleared caller's run had stored. Each is driven here as a
viewer, an operator without `view_sensitive`, a cleared caller and the local administrator.
"""

import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_agents.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.production_auth import Principal, current_principal  # noqa: E402


client = TestClient(app)
passed = 0
MASK = "***"


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def ok(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


def principal(name, *permissions):
    return Principal(id=name, display_name=name, email=None, roles=["viewer"],
                     permissions=list(permissions), project_ids=["default"])


VIEWER = principal("viewer", "view")
OPERATOR = principal("operator", "view", "edit", "execute")
CLEARED = principal("cleared", "view", "edit", "execute", "view_sensitive")


def as_caller(who, method, path, **kwargs):
    app.dependency_overrides[current_principal] = lambda: who
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(current_principal, None)


RAW = ["91000", "52000", "70500", "111-22-3333", "111-22-3334", "777-88-9999"]


def no_raw(payload, label):
    text = json.dumps(payload, default=str)
    leaked = [value for value in RAW if value in text]
    check(not leaked, f"{label} carried {leaked}")


def refused(response, label, fields):
    detail = ok(response, label, expected=403)["detail"]
    check(detail["fields"] == fields, f"{label}: refused for {detail['fields']}, expected {fields}")
    no_raw(detail, label)


# --- seed, as the local administrator ---------------------------------------------------
ok(client.post("/object-types", json={
    "id": "probe_person", "project_id": "default", "display_name": "Probe person", "description": "masking probe",
    "properties": {"name": {"type": "string"}},
}), "create probe_person")
ok(client.put("/ontology/object-types/probe_person/profile", json={
    "api_name": "ProbePerson", "primary_key": "personId", "title_key": "name", "properties": {
        "personId": {"base_type": "string", "required": True},
        "name": {"base_type": "string"},
        "team": {"base_type": "string"},
        "salary": {"base_type": "double", "sensitive": True},
        "ssn": {"base_type": "string", "sensitive": True},
    },
}), "profile")
for object_id, name, salary, ssn in (("p1", "Ada Lovelace", 91000, "111-22-3333"),
                                     ("p2", "Ada Lovelace", 52000, "111-22-3334"),
                                     ("p3", "Cy Young", 70500, "777-88-9999")):
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "team": "core", "salary": salary, "ssn": ssn},
    }), f"create {object_id}")
# A duplicate pair, matched on the SSN among other fields, so Explain quotes both SSNs.
ok(client.post("/entity-resolution/jobs", json={
    "project_id": "default", "object_type_id": "probe_person", "fields": ["name", "ssn"], "threshold": 70,
}), "entity resolution job")
ok(client.post("/agents", json={
    "id": "probe_agent", "project_id": "default", "display_name": "Probe agent",
    "allowed_object_types": ["probe_person"], "allowed_actions": [], "approval_required": True,
}), "create probe_agent")


def person(objects, object_id):
    return next(obj for obj in objects if obj["id"] == object_id)


# --- 5a: the context pack, a session, an eval run ----------------------------------------
pack = ok(as_caller(VIEWER, "get", "/agents/probe_agent/context"), "a viewer's context")
objects = pack["packs"][0]["objects"]
check(len(objects) == 3, f"the pack holds {len(objects)} objects")
check(all(obj["properties"]["salary"] == MASK and obj["properties"]["ssn"] == MASK for obj in objects), objects)
check(person(objects, "p3")["properties"]["name"] == "Cy Young", "an open property was masked")
no_raw(pack, "a viewer's context")
cleared_pack = ok(as_caller(CLEARED, "get", "/agents/probe_agent/context"), "a cleared caller's context")
check(person(cleared_pack["packs"][0]["objects"], "p1")["properties"]["salary"] == 91000, "a cleared caller reads the salary")
check(person(ok(client.get("/agents/probe_agent/context"), "the administrator's context")["packs"][0]["objects"], "p2")
      ["properties"]["ssn"] == "111-22-3334", "the administrator reads the SSN")

session = ok(as_caller(OPERATOR, "post", "/agents/probe_agent/sessions",
                       json={"user_prompt": "who is on the team", "max_context_objects": 5}), "an operator's session")
check(all(obj["properties"]["salary"] == MASK for obj in session["context"]["packs"][0]["objects"]), session["context"])
warnings = session["context"]["decision_intelligence"]["duplicate_warnings"]
check(warnings, "the session's decision context names the duplicate pair")
for warning in warnings:
    reasons = {reason["field"]: reason for reason in warning["reasons"]}
    check(reasons["ssn"]["left"] == MASK and reasons["ssn"]["right"] == MASK, f"a duplicate quoted the SSNs: {reasons}")
    check(reasons["name"]["left"] == "Ada Lovelace", f"an open reason was masked: {reasons}")
no_raw(session, "an operator's session")
cleared_session = ok(as_caller(CLEARED, "post", "/agents/probe_agent/sessions",
                               json={"user_prompt": "who is on the team"}), "a cleared caller's session")
check({reason["field"]: reason for reason in cleared_session["context"]["decision_intelligence"]["duplicate_warnings"][0]
       ["reasons"]}["ssn"]["left"] in {"111-22-3333", "111-22-3334"}, "a cleared caller's duplicate quotes the SSN")

# A filter on a masked property answers it by which objects it keeps.
for path, body in (("/agents/probe_agent/sessions", {"user_prompt": "x", "filters": {"probe_person": {"ssn": "111-22-3333"}}}),):
    refused(as_caller(OPERATOR, "post", path, json=body), "an operator's session filtered by the SSN", ["ssn"])
narrowed = ok(as_caller(OPERATOR, "post", "/agents/probe_agent/sessions",
                        json={"user_prompt": "x", "filters": {"probe_person": {"name": "Cy Young"}}}), "an open filter")
check([obj["id"] for obj in narrowed["context"]["packs"][0]["objects"]] == ["p3"], narrowed["context"]["packs"])
check(len(ok(as_caller(CLEARED, "post", "/agents/probe_agent/sessions", json={
    "user_prompt": "x", "filters": {"probe_person": {"ssn": "111-22-3333"}}}), "a cleared filter")
    ["context"]["packs"][0]["objects"]) == 1, "a cleared caller filters by the SSN")

ok(client.post("/eval-suites", json={
    "id": "probe-suite", "project_id": "default", "display_name": "Probe suite", "target_agent_id": "probe_agent",
    "cases": [{"id": "c1", "prompt": "who", "expected_context_object_types": ["probe_person"]}],
}), "an eval suite")
ok(client.post("/eval-suites", json={
    "id": "probe-suite-ssn", "project_id": "default", "display_name": "Probe suite by SSN", "target_agent_id": "probe_agent",
    "cases": [{"id": "c1", "prompt": "who", "filters": {"probe_person": {"ssn": "111-22-3333"}},
               "expected_context_object_types": ["probe_person"]}],
}), "an eval suite filtered by the SSN")
run = ok(as_caller(OPERATOR, "post", "/eval-suites/probe-suite/run"), "an operator's eval run")
check(run["score"] == 100, run)
refused(as_caller(OPERATOR, "post", "/eval-suites/probe-suite-ssn/run"), "an operator's eval run filtered by the SSN", ["ssn"])
check(ok(as_caller(CLEARED, "post", "/eval-suites/probe-suite-ssn/run"), "a cleared eval run")["score"] == 100,
      "a cleared caller's eval run filters by the SSN")

print(f"property masking agents verified: {passed} assertions passed")
