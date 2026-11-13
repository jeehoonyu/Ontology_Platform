"""R16 of GOAL_REPAIR, step 3: Object Explorer, object sets and GIS apply the mask.

O2 of FOUNDRY_UI_PLAN found it and GOAL_FOUNDATIONS filed it: every read Object Explorer makes
returned a masked property in the clear. A viewer read the salary from the object list, the
object, its profile, an object-set search, search-around and a saved set; read every SSN as the
group keys of an aggregate; read min, max and sum from the property statistics; found an SSN
by searching its text; and read a masked latitude as a map's coordinates. This drives each as a
viewer, an editor without `view_sensitive`, an operator, a cleared caller and the administrator.
"""

import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_reads.db')}"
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
EDITOR = principal("editor", "view", "edit")
OPERATOR = principal("operator", "view", "execute")
CLEARED = principal("cleared", "view", "view_sensitive")


def as_caller(who, method, path, **kwargs):
    app.dependency_overrides[current_principal] = lambda: who
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(current_principal, None)


RAW = ["91000", "52000", "70500", "111-22-3333", "444-55-6666", "777-88-9999", "8812", "37.77", "41.88"]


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
}), "person profile")
ok(client.post("/object-types", json={
    "id": "probe_badge", "project_id": "default", "display_name": "Probe badge", "description": "masking probe",
    "properties": {"code": {"type": "string"}, "pin": {"type": "string", "sensitive": True}},
}), "create probe_badge")
ok(client.post("/object-types", json={
    "id": "probe_site", "project_id": "default", "display_name": "Probe site", "description": "a masked latitude",
    "properties": {"name": {"type": "string"}, "latitude": {"type": "number", "sensitive": True}, "longitude": {"type": "number"}},
}), "create probe_site")
ok(client.post("/object-types", json={
    "id": "probe_depot", "project_id": "default", "display_name": "Probe depot", "description": "an open geometry",
    "properties": {"name": {"type": "string"}, "geometry": {"type": "object"}, "code": {"type": "string", "sensitive": True}},
}), "create probe_depot")
for object_id, name, team, salary, ssn in (("p1", "Ada", "core", 91000, "111-22-3333"),
                                           ("p2", "Bob", "core", 52000, "444-55-6666"),
                                           ("p3", "Cy", "edge", 70500, "777-88-9999")):
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "team": team, "salary": salary, "ssn": ssn},
    }), f"create {object_id}")
ok(client.post("/objects", json={"id": "b1", "project_id": "default", "object_type_id": "probe_badge",
                                 "properties": {"code": "B-1", "pin": "8812"}}), "create b1")
ok(client.post("/objects", json={"id": "s1", "project_id": "default", "object_type_id": "probe_site",
                                 "properties": {"name": "North", "latitude": 37.77, "longitude": -122.41}}), "create s1")
ok(client.post("/objects", json={"id": "d1", "project_id": "default", "object_type_id": "probe_depot",
                                 "properties": {"name": "Depot", "code": "8812",
                                                "geometry": {"type": "Point", "coordinates": [-87.62, 41.88]}}}), "create d1")
ok(client.post("/link-types", json={
    "id": "probe_holds", "project_id": "default", "display_name": "Holds", "description": "probe",
    "source_object_type_id": "probe_person", "target_object_type_id": "probe_badge", "cardinality": "MANY_TO_MANY",
}), "link type")
ok(client.post("/links", json={"id": "h1", "project_id": "default", "link_type_id": "probe_holds",
                               "source_object_id": "p1", "target_object_id": "b1"}), "p1 holds b1")
ok(client.post("/object-sets/saved", json={"id": "probe-444", "project_id": "default", "display_name": "SSNs from 444",
                                          "object_type_id": "probe_person", "filters": {"ssn": {"contains": "444"}}}), "a set over ssn")
ok(client.post("/object-sets/saved", json={"id": "probe-core", "project_id": "default", "display_name": "Core",
                                          "object_type_id": "probe_person", "filters": {"team": "core"}}), "a set over team")
ok(client.post("/gis/map-layers", json={"id": "probe-sites", "project_id": "default", "display_name": "Sites",
                                        "object_type_id": "probe_site"}), "a layer of sites")
ok(client.post("/gis/map-layers", json={"id": "probe-depots", "project_id": "default", "display_name": "Depots",
                                        "object_type_id": "probe_depot"}), "a layer of depots")

# --- the object, the list and the profile ---------------------------------------------------
for path in ("/api/v1/objects/probe_person/p1", "/objects/probe_person/p1"):
    obj = ok(as_caller(VIEWER, "get", path), f"a viewer's {path}")
    check(obj["properties"]["salary"] == MASK and obj["properties"]["ssn"] == MASK and obj["properties"]["name"] == "Ada", obj)
listed = ok(as_caller(VIEWER, "get", "/api/v1/objects/probe_person"), "a viewer's list")
check(len(listed) == 3 and all(row["properties"]["salary"] == MASK for row in listed), listed)
no_raw(listed, "a viewer's list")
profile = ok(as_caller(VIEWER, "get", "/objects/probe_person/p1/profile"), "a viewer's profile")
check(profile["object"]["properties"]["ssn"] == MASK, profile["object"])
check(profile["linked_objects"][0]["properties"] == {"code": "B-1", "pin": MASK}, profile["linked_objects"])
no_raw(profile, "a viewer's profile")
site_profile = ok(as_caller(VIEWER, "get", "/objects/probe_site/s1/profile"), "a viewer's site profile")
check(site_profile["object"]["spatial"] is None and site_profile["metrics"]["has_geometry"] is False, site_profile)
no_raw(site_profile, "a viewer's site profile")
cleared_obj = ok(as_caller(CLEARED, "get", "/api/v1/objects/probe_person/p2"), "a cleared object")
check(cleared_obj["properties"]["ssn"] == "444-55-6666", cleared_obj)
check(ok(client.get("/objects/probe_site/s1/profile"), "the administrator's site profile")["metrics"]["has_geometry"] is True, "admin geometry")

# --- object sets ---------------------------------------------------------------------------
found = ok(as_caller(VIEWER, "post", "/object-sets/search", json={"object_type_id": "probe_person", "filters": {"team": "core"}}), "search")
check(found["count"] == 2 and all(obj["properties"]["salary"] == MASK for obj in found["objects"]), found)
no_raw(found, "a viewer's search")
refused(as_caller(VIEWER, "post", "/object-sets/search", json={"object_type_id": "probe_person", "filters": {"ssn": {"contains": "444"}}}),
        "a viewer's ssn filter", ["ssn"])
refused(as_caller(VIEWER, "post", "/object-sets/search", json={"object_type_id": "probe_person", "filters": [{"field": "salary", "gt": 60000}]}),
        "a viewer's list-shape salary filter", ["salary"])
refused(as_caller(VIEWER, "post", "/object-sets/search", json={"object_type_id": "probe_person", "filters": {"properties": {"contains": "444-55"}}}),
        "a viewer's filter on the whole blob", ["salary", "ssn"])
refused(as_caller(VIEWER, "post", "/object-sets/search", json={"object_type_id": "probe_person", "filters": {"lineage.merge_conflicts.p2.ssn": "x"}}),
        "a viewer's filter on merge conflicts", ["salary", "ssn"])
refused(as_caller(VIEWER, "post", "/object-sets/aggregate", json={"object_type_id": "probe_person", "group_by": "ssn"}),
        "a viewer's group by ssn", ["ssn"])
refused(as_caller(VIEWER, "post", "/object-sets/aggregate", json={"object_type_id": "probe_person", "group_by": "properties"}),
        "a viewer's group by the blob", ["salary", "ssn"])
refused(as_caller(VIEWER, "post", "/object-sets/aggregate", json={"object_type_id": "probe_person", "metrics": [{"operation": "avg", "field": "salary"}]}),
        "a viewer's avg salary", ["salary"])
teams = ok(as_caller(VIEWER, "post", "/object-sets/aggregate", json={"object_type_id": "probe_person", "group_by": "team"}), "group by team")
no_raw(teams, "a viewer's group by team")
cleared_groups = ok(as_caller(CLEARED, "post", "/object-sets/aggregate", json={"object_type_id": "probe_person", "group_by": "ssn"}), "cleared group by ssn")
check("444-55-6666" in json.dumps(cleared_groups), cleared_groups)
refused(as_caller(EDITOR, "post", "/object-sets/facets/refresh", json={"object_type_id": "probe_person", "field": "ssn"}),
        "an uncleared editor's ssn rollup", ["ssn"])
around = ok(as_caller(VIEWER, "post", "/object-sets/search-around", json={"object_ids": ["p1"]}), "search-around")
nodes = {node["id"]: node for node in around["nodes"]}
check(nodes["p1"]["properties"]["salary"] == MASK and nodes["b1"]["properties"]["pin"] == MASK, nodes)
no_raw(around, "a viewer's search-around")
refused(as_caller(VIEWER, "get", "/object-sets/saved/probe-444/objects"), "a viewer's set over ssn", ["ssn"])
core = ok(as_caller(VIEWER, "get", "/object-sets/saved/probe-core/objects"), "a viewer's set over team")
check(core["count"] == 2, core)
no_raw(core, "a viewer's set over team")

# --- GIS -----------------------------------------------------------------------------------
refused(as_caller(VIEWER, "post", "/gis/spatial-query", json={"object_type_id": "probe_site", "bbox": [-180, -90, 180, 90]}),
        "a viewer's spatial query over a masked latitude", ["latitude"])
refused(as_caller(VIEWER, "post", "/gis/feature-collection", json={"object_type_id": "probe_site"}),
        "a viewer's sites as features", ["latitude"])
refused(as_caller(OPERATOR, "post", "/gis/geofence/evaluate", json={"object_type_id": "probe_site", "bbox": [-123, 37, -122, 38]}),
        "an operator's geofence over a masked latitude", ["latitude"])
refused(as_caller(VIEWER, "get", "/gis/map-layers/probe-sites/features"), "a viewer's layer of sites", ["latitude"])
depots = ok(as_caller(VIEWER, "post", "/gis/feature-collection", json={"object_type_id": "probe_depot"}), "a viewer's depots")
check(depots["features"][0]["properties"]["code"] == MASK and depots["features"][0]["geometry"]["coordinates"] == [-87.62, 41.88], depots)
spatial = ok(as_caller(VIEWER, "post", "/gis/spatial-query", json={"object_type_id": "probe_depot", "bbox": [-180, -90, 180, 90]}), "depots")
check(spatial["objects"][0]["properties"]["code"] == MASK, spatial["objects"])
fence = ok(as_caller(OPERATOR, "post", "/gis/geofence/evaluate", json={"object_type_id": "probe_depot", "bbox": [-88, 41, -87, 42]}), "fence")
check(fence["inside"][0]["properties"]["code"] == MASK, fence)
layer = ok(as_caller(VIEWER, "get", "/gis/map-layers/probe-depots/features"), "a viewer's layer of depots")
check(layer["features"][0]["properties"]["code"] == MASK, layer["features"])
refused(as_caller(VIEWER, "post", "/gis/feature-collection", json={"object_type_id": "probe_depot", "filters": {"code": "8812"}}),
        "a viewer's depots filtered by code", ["code"])
cleared_sites = ok(as_caller(CLEARED, "post", "/gis/feature-collection", json={"object_type_id": "probe_site"}), "cleared sites")
check(cleared_sites["features"][0]["geometry"]["coordinates"][1] == 37.77, cleared_sites)

# --- Object Explorer -----------------------------------------------------------------------
by_text = ok(as_caller(VIEWER, "post", "/object-explorer/query", json={"object_type_id": "probe_person", "query": "444-55-6666"}), "text ssn")
check(by_text["result_count"] == 0, by_text)
bob = ok(as_caller(VIEWER, "post", "/object-explorer/query", json={
    "object_type_id": "probe_person", "query": "Bob", "selected_ids": ["p1"]}), "a viewer's explorer")
check(bob["result_count"] == 1 and bob["objects"][0]["properties"]["ssn"] == MASK, bob["objects"])
check(not any(facet["field"] in {"salary", "ssn"} for facet in bob["facets"]), [facet["field"] for facet in bob["facets"]])
check(bob["selected_objects"][0]["object"]["properties"]["salary"] == MASK, bob["selected_objects"])
check(bob["selected_objects"][0]["linked_objects"][0]["properties"]["pin"] == MASK, bob["selected_objects"])
no_raw(bob, "a viewer's explorer")
refused(as_caller(VIEWER, "post", "/object-explorer/query", json={"object_type_id": "probe_person", "chart_fields": ["salary"]}),
        "a viewer's salary chart", ["salary"])
refused(as_caller(VIEWER, "post", "/object-explorer/query", json={"object_type_id": "probe_person", "filters": {"ssn": "444-55-6666"}}),
        "a viewer's explorer filtered by ssn", ["ssn"])
for route, body, fields in (
    ("histogram", {"field": "salary"}, ["salary"]),
    ("property-stats", {"field": "salary"}, ["salary"]),
    ("listogram", {"field": "ssn"}, ["ssn"]),
    ("statistics-table", {"fields": ["team", "salary"]}, ["salary"]),
    ("single-statistic", {"field": "salary", "statistic": "max"}, ["salary"]),
    ("grid-plot", {"row_field": "team", "col_field": "ssn"}, ["ssn"]),
    ("property-stats", {"field": "team", "filters": {"salary": {"gt": 60000}}}, ["salary"]),
):
    refused(as_caller(VIEWER, "post", f"/object-explorer/{route}", json={"object_type_id": "probe_person", **body}),
            f"a viewer's {route} over {fields}", fields)
team_stats = ok(as_caller(VIEWER, "post", "/object-explorer/property-stats", json={"object_type_id": "probe_person", "field": "team"}), "team stats")
check(team_stats["distinct"] == 2, team_stats)
cleared_max = ok(as_caller(CLEARED, "post", "/object-explorer/single-statistic", json={
    "object_type_id": "probe_person", "field": "salary", "statistic": "max"}), "a cleared max")
check(cleared_max["value"] == 91000, cleared_max)

print(f"property masking reads verified: {passed} assertions passed")
