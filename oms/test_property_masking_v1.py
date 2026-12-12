"""R16 of GOAL_REPAIR: the typed v1 reads apply the property mask to everything they compute.

`POST /api/v1/objects/query` masked the page it returned and nothing else. A viewer without
`view_sensitive` could read a masked salary as `max(salary)`, decode it from the cursor of a
query sorted by it, test an SSN with a `starts_with` filter, and read a deprecated sensitive
property in the clear. This drives each of those as a viewer, an administrator's `*` and a
caller holding `view_sensitive`, and the history route, whose change events carry the same
values.
"""

import base64
import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_v1.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app import models  # noqa: E402
from app.production_auth import Principal, current_principal  # noqa: E402


client = TestClient(app)
passed = 0


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def ok(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


VIEWER = Principal(id="viewer", display_name="Viewer", email=None, roles=["viewer"],
                   permissions=["view"], project_ids=["default"])
CLEARED = Principal(id="cleared", display_name="Cleared", email=None, roles=["viewer"],
                    permissions=["view", "view_sensitive"], project_ids=["default"])


def as_caller(principal, method, path, **kwargs):
    app.dependency_overrides[current_principal] = lambda: principal
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(current_principal, None)


# --- seed: as the local administrator -----------------------------------------------------
ok(client.post("/object-types", json={
    "id": "probe_person", "project_id": "default", "display_name": "Probe person", "description": "masking probe",
    "properties": {"name": {"type": "string"}},
}), "create probe_person")
ok(client.put("/ontology/object-types/probe_person/profile", json={
    "api_name": "ProbePerson", "primary_key": "personId", "title_key": "name", "properties": {
        "personId": {"base_type": "string", "required": True},
        "name": {"base_type": "string"},
        "salary": {"base_type": "double", "sensitive": True},
        "ssn": {"base_type": "string", "sensitive": True},
        "old": {"base_type": "string", "sensitive": True, "status": "deprecated"},
        "gone": {"base_type": "string", "sensitive": True},
        "homeLat": {"base_type": "double", "sensitive": True},
        "homeLon": {"base_type": "double"},
    },
}), "profile with sensitive properties")
PEOPLE = (("p1", "Ada", 91000.0, "111-22-3333", "legacy-p1", 51.5, -0.12),
          ("p2", "Bob", 52000.0, "444-55-6666", "legacy-p2", 40.7, -74.0),
          ("p3", "Cy", 70500.0, "777-88-9999", "legacy-p3", 37.8, -122.4))
for object_id, name, salary, ssn, old, lat, lon in PEOPLE:
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "salary": salary, "ssn": ssn, "old": old,
                       "gone": f"gone-{object_id}", "homeLat": lat, "homeLon": lon},
    }), f"create {object_id}")
RAW_VALUES = [str(int(row[2])) for row in PEOPLE] + [row[3] for row in PEOPLE]

# `gone` leaves the profile: its definition is archived, and its values stay on the objects.
ok(client.put("/ontology/object-types/probe_person/profile", json={
    "api_name": "ProbePerson", "primary_key": "personId", "title_key": "name", "properties": {
        "personId": {"base_type": "string", "required": True},
        "name": {"base_type": "string"},
        "salary": {"base_type": "double", "sensitive": True},
        "ssn": {"base_type": "string", "sensitive": True},
        "old": {"base_type": "string", "sensitive": True, "status": "deprecated"},
        "homeLat": {"base_type": "double", "sensitive": True},
        "homeLon": {"base_type": "double"},
    },
}), "profile without gone")
ok(client.post("/action-types", json={
    "id": "set_salary", "project_id": "default", "display_name": "Set salary", "description": "masking probe",
    "parameters": {"object_id": {"type": "string"}, "salary": {"type": "number"}},
    "rules": {"object_mutations": [{"object_type_id": "probe_person", "object_id_param": "object_id", "set": {"salary": "$salary"}}]},
}), "create set_salary")
ok(client.post("/actions/execute", json={
    "action_type_id": "set_salary", "parameters": {"object_id": "p1", "salary": 93000}, "idempotency_key": "mask-salary-1",
}), "raise p1's salary")

# A type whose sensitive flag lives only in its stored spec: a writer that skipped
# materialization (mcp_tools' upsert does) leaves no definition row behind.
ok(client.post("/object-types", json={
    "id": "probe_badge", "project_id": "default", "display_name": "Probe badge", "description": "spec-only",
    "properties": {"code": {"type": "string"}},
}), "create probe_badge")
ok(client.post("/objects", json={
    "id": "b1", "project_id": "default", "object_type_id": "probe_badge", "properties": {"code": "B-1", "pin": "8812"},
}), "create b1")

link_type = ok(client.post("/link-types", json={
    "id": "probe_knows", "project_id": "default", "display_name": "Knows", "description": "probe",
    "source_object_type_id": "probe_person", "target_object_type_id": "probe_person", "cardinality": "MANY_TO_MANY",
}), "create link type")
ok(client.post("/links", json={"id": "k1", "project_id": "default", "link_type_id": "probe_knows",
                               "source_object_id": "p1", "target_object_id": "p2"}), "link p1 to p2")

# Last, after every route that re-materializes the project's definitions (a link type does).
with SessionLocal() as db:
    badge = db.get(models.ObjectType, "probe_badge")
    badge.properties = {"code": {"type": "string"}, "pin": {"type": "string", "sensitive": True}}
    db.commit()
    from app.ontology_runtime_v1 import OntologyPropertyDefinition
    pin_rows = db.query(OntologyPropertyDefinition).filter_by(object_type_id="probe_badge", property_name="pin").count()
check(pin_rows == 0, f"the badge's pin has {pin_rows} definition rows; the spec-only case needs none")


def query(principal, **body):
    return as_caller(principal, "post", "/api/v1/objects/query",
                     json={"project_id": "default", "object_type_id": "probe_person", **body})


def refused(response, label, fields, use):
    detail = ok(response, label, expected=403)["detail"]
    check(detail["fields"] == fields, f"{label}: refused for {detail['fields']}, expected {fields}")
    check(detail["uses"] == [use], f"{label}: refused as {detail['uses']}, expected [{use}]")
    text = json.dumps(detail)
    check(not any(value in text for value in RAW_VALUES), f"{label}: the refusal itself carried a value: {text}")


# --- computed over a masked property: refused before any SQL -------------------------------
refused(query(VIEWER, aggregates=[{"name": "mx", "operation": "max", "field": "salary"}]),
        "a viewer's max(salary)", ["salary"], "aggregate")
refused(query(VIEWER, aggregates=[{"operation": "sum", "field": "properties.salary"}]),
        "a viewer's sum(properties.salary)", ["salary"], "aggregate")
refused(query(VIEWER, aggregates=[{"operation": "count", "field": "ssn"}]),
        "a viewer's count(ssn)", ["ssn"], "aggregate")
# Grouping or counting distinct whole blobs tells rows apart by their masked values too.
refused(query(VIEWER, aggregates=[{"operation": "distinct_count", "field": "properties"}]),
        "a viewer's distinct_count(properties)", ["gone", "homeLat", "old", "salary", "ssn"], "aggregate")
refused(query(VIEWER, order_by=[{"field": "salary", "direction": "desc"}]),
        "a viewer's order by salary", ["salary"], "order_by")
refused(query(VIEWER, filters=[{"field": "ssn", "operator": "starts_with", "value": "444"}]),
        "a viewer's ssn starts_with filter", ["ssn"], "filter")
refused(query(VIEWER, filters=[{"field": "ssn", "operator": "is_null"}]),
        "a viewer's ssn is_null filter", ["ssn"], "filter")
# A filter or sort names only ACTIVE indexed fields, so a deprecated or archived one is refused
# as unknown before the mask is reached; an aggregate is not held to that list.
unknown = ok(query(VIEWER, filters=[{"field": "old", "operator": "eq", "value": "legacy-p1"}]),
             "a viewer's filter on a deprecated property", expected=422)
check(unknown["detail"]["fields"] == ["old"], unknown)
refused(query(VIEWER, aggregates=[{"name": "mx", "operation": "max", "field": "old"}]),
        "a viewer's max over a deprecated sensitive property", ["old"], "aggregate")
refused(query(VIEWER, aggregates=[{"name": "mx", "operation": "min", "field": "gone"}]),
        "a viewer's min over an archived sensitive property", ["gone"], "aggregate")
refused(query(VIEWER, spatial={"latitude_field": "homeLat", "longitude_field": "homeLon",
                               "latitude": 51.5, "longitude": -0.12, "radius_meters": 1000}),
        "a viewer's radius over a masked latitude", ["homeLat"], "spatial")
refused(as_caller(VIEWER, "post", "/api/v1/objects/query", json={
    "project_id": "default", "object_type_id": "probe_badge", "aggregates": [{"operation": "max", "field": "pin"}]}),
    "a viewer's max over a spec-only sensitive property", ["pin"], "aggregate")

# --- returned: masked on the page, and the cursor carries no masked key ----------------------
page = ok(query(VIEWER, order_by=[{"field": "name", "direction": "asc"}], limit=1), "a viewer's page by name")
first = page["objects"][0]["properties"]
check(first["name"] == "Ada", first)
for field in ("salary", "ssn", "old", "gone", "homeLat"):
    check(first[field] == "***", f"{field} was not masked: {first}")
check(first["homeLon"] == -0.12, first)
check(page["query_plan"]["masked_fields"] == ["gone", "homeLat", "old", "salary", "ssn"], page["query_plan"])
cursor = json.loads(base64.urlsafe_b64decode(page["next_cursor"] + "==="))
check(cursor["keys"] == ["Ada", "p1"], f"the cursor carries {cursor['keys']}")
badge_page = ok(as_caller(VIEWER, "post", "/api/v1/objects/query", json={
    "project_id": "default", "object_type_id": "probe_badge"}), "a viewer's badge page")
check(badge_page["objects"][0]["properties"] == {"code": "B-1", "pin": "***"}, badge_page["objects"])
counted = ok(query(VIEWER, aggregates=[{"name": "people", "operation": "count", "field": "id"}]), "a viewer's count(id)")
check(counted["aggregates"]["people"] == 3, counted["aggregates"])

graph = ok(as_caller(VIEWER, "post", "/api/v1/graph/query",
                     json={"project_id": "default", "seed_object_ids": ["p1"], "depth": 1}), "a viewer's graph")
for node in graph["nodes"]:
    check(node["properties"]["salary"] == "***" and node["properties"]["old"] == "***", node)
check("probe_person.old" in graph["query_plan"]["masked_fields"], graph["query_plan"])

history = ok(as_caller(VIEWER, "get", "/api/v1/objects/probe_person/p1/history"), "a viewer's history")
for event in history["events"]:
    for state in (event["before_state"], event["after_state"]):
        if state:
            check(state.get("salary") == "***" and state.get("ssn") == "***", f"history state unmasked: {state}")
            check(state.get("name") == "Ada", state)
check(history["events"][0]["changed_fields"] == ["salary"] or "salary" in history["events"][0]["changed_fields"],
      history["events"][0]["changed_fields"])

# --- a caller who may see them sees them ---------------------------------------------------
cleared = ok(query(CLEARED, aggregates=[{"name": "mx", "operation": "max", "field": "salary"}]), "a cleared max(salary)")
check(cleared["aggregates"]["mx"] == 93000, cleared["aggregates"])
cleared_page = ok(query(CLEARED, order_by=[{"field": "salary", "direction": "desc"}], limit=1), "a cleared page by salary")
check(cleared_page["objects"][0]["properties"]["ssn"] == "111-22-3333", cleared_page["objects"][0])
check(cleared_page["query_plan"]["masked_fields"] == [], cleared_page["query_plan"])
admin_history = ok(client.get("/api/v1/objects/probe_person/p1/history"), "the administrator's history")
check(admin_history["events"][0]["after_state"]["salary"] == 93000, admin_history["events"][0])
admin = ok(client.post("/api/v1/objects/query", json={
    "project_id": "default", "object_type_id": "probe_person",
    "filters": [{"field": "ssn", "operator": "starts_with", "value": "444"}]}), "the administrator's ssn filter")
check(admin["total"] == 1 and admin["objects"][0]["properties"]["ssn"] == "444-55-6666", admin)

print(f"property masking v1 verified: {passed} assertions passed")
