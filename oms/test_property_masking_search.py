"""R16 of GOAL_REPAIR, step 4: global search neither matches, titles nor returns a masked property.

GOAL_HOME's BV named it at H2a and left it to O2: a viewer who searched `444-55-6666` was
handed the person whose SSN it is, and with `include_payload` the SSN itself. The hit answers the
value even with no payload: it says which object holds it. So for a caller without
`view_sensitive` the masked keys leave what a term is matched against, the title and the payload,
and the counts come from the same match, so a total cannot answer either. A type whose masked key
no JSON path names safely is not matched by its properties at all.

Driven as a viewer, a cleared caller and the local administrator, through `GET /search` (what
Quicksearch and Assist ask) and `POST /search/query`.
"""

import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_search.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.dialects import postgresql, sqlite  # noqa: E402

from app import models, platform_core, property_masking  # noqa: E402
from app.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.production_auth import Principal, current_principal  # noqa: E402
from request_cost import counting  # noqa: E402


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
CLEARED = principal("cleared", "view", "view_sensitive")
ADMIN = None  # the local administrator: no override


def search(who, q, kinds=("object",), payload=False):
    """GET /search, and POST /search/query with the payload when asked; both must agree."""
    if who is not None:
        app.dependency_overrides[current_principal] = lambda: who
    try:
        query = "&".join([f"q={q}", *(f"kind={kind}" for kind in kinds)])
        got = ok(client.get(f"/search?{query}"), f"GET /search?{query}")
        posted = ok(client.post("/search/query", json={"q": q, "kinds": list(kinds), "include_payload": payload}),
                    f"POST /search/query {q}")
    finally:
        app.dependency_overrides.pop(current_principal, None)
    check([(row["kind"], row["id"]) for row in got["results"]] == [(row["kind"], row["id"]) for row in posted["results"]]
          and got["total"] == posted["total"], f"{q}: GET and POST answered differently")
    return posted if payload else got


def ids(body):
    return [row["id"] for row in body["results"] if row["kind"] == "object"]


RAW = ["52000", "444-55-6666", "8812", "Secretname", "Hiddenname", "HX-9911"]


def no_raw(body, label):
    # `query` echoes what was asked; everything else is what search answered.
    leaked = [value for value in RAW if value in json.dumps({**body, "query": None}, default=str)]
    check(not leaked, f"{label} carried {leaked}")


# --- seed, as the local administrator ---------------------------------------------------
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
    },
}), "person profile")
for object_id, name, salary, ssn in (("p1", "Ada", 91000, "111-22-3333"), ("p2", "Bob", 52000, "444-55-6666")):
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "salary": salary, "ssn": ssn},
    }), f"create {object_id}")
ok(client.post("/object-types", json={
    "id": "probe_badge", "project_id": "default", "display_name": "Probe badge", "description": "masking probe",
    "properties": {"code": {"type": "string"}, "pin": {"type": "string", "sensitive": True}},
}), "create probe_badge")
ok(client.post("/objects", json={"id": "b1", "project_id": "default", "object_type_id": "probe_badge",
                                 "properties": {"code": "B-1", "pin": "8812"}}), "create b1")
# A masked name, with an open title to fall to; and a masked name with none.
ok(client.post("/object-types", json={
    "id": "probe_alias", "project_id": "default", "display_name": "Probe alias", "description": "a masked name",
    "properties": {"name": {"type": "string", "sensitive": True}, "title": {"type": "string"}},
}), "create probe_alias")
ok(client.post("/objects", json={"id": "alias1", "project_id": "default", "object_type_id": "probe_alias",
                                 "properties": {"name": "Zed Secretname", "title": "Visible Heading"}}), "create alias1")
ok(client.post("/object-types", json={
    "id": "probe_anon", "project_id": "default", "display_name": "Probe anon", "description": "a masked name, no title",
    "properties": {"name": {"type": "string", "sensitive": True}},
}), "create probe_anon")
ok(client.post("/objects", json={"id": "anonq1", "project_id": "default", "object_type_id": "probe_anon",
                                 "properties": {"name": "Quill Hiddenname"}}), "create anonq1")
# A masked key no JSON path names safely.
ok(client.post("/object-types", json={
    "id": "probe_hyph", "project_id": "default", "display_name": "Probe hyph", "description": "an unsafe masked key",
    "properties": {"label": {"type": "string"}, "badge-code": {"type": "string", "sensitive": True}},
}), "create probe_hyph")
ok(client.post("/objects", json={"id": "hyphq1", "project_id": "default", "object_type_id": "probe_hyph",
                                 "properties": {"label": "Harborview", "badge-code": "HX-9911"}}), "create hyphq1")


# --- a viewer is not found what a masked value holds --------------------------------------
for value, label in (("444-55-6666", "an SSN"), ("52000", "a salary"), ("8812", "a badge PIN"),
                     ("Secretname", "a masked name"), ("Hiddenname", "a masked name with no title to fall to"),
                     ("HX-9911", "a masked key no path names")):
    body = search(VIEWER, value)
    check(body["count"] == 0 and body["total"] == 0 and body["counts"] == {"object": 0},
          f"a viewer searching {label} found {ids(body)}, total {body['total']}")
    body = search(VIEWER, value, kinds=(), payload=True)
    check(body["counts"]["object"] == 0, f"with no kind asked, {label} still found an object: {body['counts']}")
    no_raw(body, f"every kind, searching {label}")

# What is open still finds it, and the payload masks what is not.
body = search(VIEWER, "Bob", payload=True)
check(ids(body) == ["p2"], f"a viewer searching Bob found {ids(body)}")
hit = body["results"][0]
check(hit["title"] == "Bob", f"Bob's title is {hit['title']}")
properties = hit["payload"]["properties"]
check(properties["ssn"] == MASK and properties["salary"] == MASK, f"the payload carried {properties}")
check(properties["name"] == "Bob" and properties["personId"] == "p2", f"the open properties were masked: {properties}")
no_raw(body, "Bob's hit")
body = search(VIEWER, "B-1", payload=True)
check(ids(body) == ["b1"] and body["results"][0]["payload"]["properties"]["pin"] == MASK, f"the badge hit: {body}")

# A masked name falls to the title, and a masked title to the id.
body = search(VIEWER, "Visible", payload=True)
check(ids(body) == ["alias1"] and body["results"][0]["title"] == "Visible Heading",
      f"alias1's title for a viewer: {body['results']}")
check(body["results"][0]["payload"]["properties"]["name"] == MASK, "alias1's masked name was returned")
body = search(VIEWER, "anonq1")
check(ids(body) == ["anonq1"] and body["results"][0]["title"] == "anonq1",
      f"anonq1 is found by its id and titled by it: {body['results']}")
no_raw(body, "anonq1's hit")

# A type with an unsafe masked key is not matched by its properties, open ones included.
check(ids(search(VIEWER, "Harborview")) == [], "the unsafe-key type was matched by its properties")
body = search(VIEWER, "hyphq1", payload=True)
check(ids(body) == ["hyphq1"], f"the unsafe-key type is still found by its id: {body['results']}")
check(body["results"][0]["payload"]["properties"] == {"label": "Harborview", "badge-code": MASK},
      f"the unsafe-key payload: {body['results'][0]['payload']}")

# The order a page is cut in reads the scrubbed title, not the masked name.
body = search(VIEWER, "probe_alias")
check(ids(body) == ["alias1"] and body["results"][0]["title"] == "Visible Heading", f"by type: {body['results']}")


# --- a cleared caller and the administrator are not changed -------------------------------
for who, label in ((CLEARED, "a cleared caller"), (ADMIN, "the administrator")):
    body = search(who, "444-55-6666", payload=True)
    check(ids(body) == ["p2"] and body["results"][0]["payload"]["properties"]["ssn"] == "444-55-6666",
          f"{label} searching the SSN: {body['results']}")
    body = search(who, "Secretname")
    check(ids(body) == ["alias1"] and body["results"][0]["title"] == "Zed Secretname",
          f"{label} sees alias1's name as its title: {body['results']}")
    check(ids(search(who, "Harborview")) == ["hyphq1"], f"{label} matches the unsafe-key type's properties")

# The administrator pays nothing for the mask: no definition is read, and the cached table is
# the one it was before a viewer searched.
with counting(engine) as statements:
    ok(client.get("/search?q=Bob&kind=object"), "admin search")
check(not [s for s in statements if "ontology_property_definitions" in s],
      "the administrator's search read the property definitions")
app.dependency_overrides[current_principal] = lambda: VIEWER
with counting(engine) as statements:
    ok(client.get("/search?q=Bob&kind=object"), "viewer search")
with counting(engine) as unasked:
    ok(client.get("/search?q=Bob&kind=dataset"), "viewer search, no objects asked")
app.dependency_overrides.pop(current_principal, None)
check([s for s in statements if "ontology_property_definitions" in s], "a viewer's search did not read the mask")
check(not [s for s in unasked if "ontology_property_definitions" in s],
      "a viewer's search that asks for no object read the mask")
cached = next(table for table in platform_core._search_tables() if table.model is models.ObjectInstance)
check(cached.fields[2] is models.ObjectInstance.properties, "the cached object table was changed for a viewer")


# --- both dialects ----------------------------------------------------------------------
mask = property_masking.PropertyMask({"probe_person": frozenset({"ssn", "salary"}), "probe_hyph": frozenset({"badge-code"}),
                                      "probe_alias": frozenset({"name"})})
for dialect, compiler, expect in (("postgresql", postgresql.dialect(), ("ARRAY[", " - ")),
                                  ("sqlite", sqlite.dialect(), ("json_remove(",))):
    table = platform_core._masked_object_table(cached, mask, dialect)
    text = str(table.fields[2].compile(dialect=compiler))
    check(all(part in text for part in expect), f"{dialect} scrubs with {expect}: {text}")
    check(text.count("WHEN") == 3 and "NULL" in text, f"{dialect}: one branch a masked type, the unsafe one NULL: {text}")
    title = str(table.title.compile(dialect=compiler))
    check("CASE WHEN" in title and title.count("CASE") == 1, f"{dialect}: only the masked name is hidden from the title: {title}")
check(cached.fields[2] is models.ObjectInstance.properties and cached.title is not table.title,
      "the cached table is untouched by building a masked one")

print(f"property masking search verified: {passed} assertions passed")
