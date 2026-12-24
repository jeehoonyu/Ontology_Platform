"""A query for a type may ask for its subtypes too (D7).

PLAN_MIDTERM_2026-12-24 D7. Since I52 a package version records each object type's `parents`,
but the runtime treated every type alone: a `Party` list showed no `Person`. Now:

  * Install copies each type's parents onto the installed type (`__manager.parents`), mapped to
    the installed ids, and an upgrade or re-install keeps them right; capture carries them back.
  * `include_subtypes` (default off) on the object list (`GET /objects/{type}`) and on object
    search (`POST /object-sets/search`) covers the type and every type below it in the same
    project. Off, the answer is what it was.
  * A cycle in parents ends, a type in another project is not pulled in, and the total, the
    pages and the cursor count the whole set.

  python oms/test_include_subtypes.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'include_subtypes.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_interchange as oi, production_auth, type_hierarchy  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


client = TestClient(app)
ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
dana = production_auth.Principal("dana", "Dana", "dana@example.test", ["administrator"],
                                 ["view", "edit", "execute", "publish", "deploy", "export", "restore", "administer"],
                                 organization_id="acme", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: dana
for project in ("models", "desk", "other"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "acme", "display_name": project.title()}),
       f"create project {project}", 201)

MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/fibo-lite#> .
ex:Party a owl:Class .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Party ; rdfs:range xsd:string .
ex:region a owl:DatatypeProperty ; rdfs:domain ex:Party ; rdfs:range xsd:string .
ex:Person a owl:Class ; rdfs:subClassOf ex:Party .
ex:Employee a owl:Class ; rdfs:subClassOf ex:Person .
ex:Account a owl:Class .
"""
manifest = oi.import_text(MODEL, "turtle", package_id="parties").manifest
declared = {item["id"]: item.get("parents") for item in manifest["object_types"]}
check(declared == {"Party": None, "Person": ["Party"], "Employee": ["Person"], "Account": None},
      "the Turtle import records the hierarchy (I52)", declared)


def publish(package_id, version, body):
    created = ok(client.post(f"/ontology-packages/{package_id}/versions", json={"version": version, "manifest": body}),
                 f"{package_id} {version}", 201)
    check(created["validation"]["status"] == "PASS", f"{package_id} {version} validates", created["validation"])
    ok(client.post(f"/ontology-packages/{package_id}/versions/{version}/publish", json={"expected_checksum": created["checksum"]}),
       f"publish {package_id} {version}")


ok(client.post("/ontology-packages", json={"id": "parties", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Parties"}), "create package", 201)
publish("parties", "1.0.0", manifest)
ok(client.post("/ontology-packages/parties/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "f"}),
   "install under namespace f", 201)


def stored_parents():
    with SessionLocal() as db:
        return {row.id: type_hierarchy.recorded_parents(row.properties)
                for row in db.query(models.ObjectType).filter(models.ObjectType.project_id == "desk").all()}


check(stored_parents() == {"f__Party": [], "f__Person": ["f__Party"], "f__Employee": ["f__Person"], "f__Account": []},
      "install copies each type's parents, mapped to the installed ids", stored_parents())

# Objects: one Party, two Persons, three Employees, one Account.
counts = {"f__Party": 1, "f__Person": 2, "f__Employee": 3, "f__Account": 1}
for type_id, count in counts.items():
    for n in range(count):
        ok(client.post("/objects", json={"id": f"{type_id}.{n}", "project_id": "desk", "object_type_id": type_id,
                                         "properties": {"id": f"{type_id}.{n}", "name": f"{type_id} {n}", "region": "east" if n % 2 == 0 else "west"}}),
           f"create {type_id} {n}")

# Another project: a type that names desk's Party as a parent, with an object of its own.
with SessionLocal() as db:
    db.add(models.ObjectType(id="o__Intruder", project_id="other", display_name="Intruder", description=None,
                             properties={"name": {"type": "string"}, "__manager": {"parents": ["f__Party"]}}, created_at=0, updated_at=0))
    db.add(models.ObjectInstance(id="o__Intruder.0", project_id="other", object_type_id="o__Intruder",
                                 properties={"name": "x", "region": "east"}, lineage={}, created_at=0, updated_at=0))
    db.commit()

party_only = {"f__Party.0"}
party_tree = {f"{t}.{n}" for t in ("f__Party", "f__Person", "f__Employee") for n in range(counts[t])}

# --- The object list -----------------------------------------------------------------------------

plain = ok(client.get("/objects/f__Party"), "list Party")
check({row["id"] for row in plain} == party_only, "without the flag the list is Party's alone", plain)
off = ok(client.get("/objects/f__Party", params={"include_subtypes": "false"}), "list Party, flag off")
check(off == plain, "the flag off answers exactly as before", off)
wide = ok(client.get("/objects/f__Party", params={"include_subtypes": "true"}), "list Party with subtypes")
check({row["id"] for row in wide} == party_tree and len(wide) == 6, "with it, Party, Person and Employee objects", wide)
check(not any(row["object_type_id"] in ("f__Account", "o__Intruder") for row in wide),
      "and no unrelated type, nor the other project's type that names Party", [row["object_type_id"] for row in wide])
person = ok(client.get("/objects/f__Person", params={"include_subtypes": "true"}), "list Person with subtypes")
check({row["id"] for row in person} == {f"f__Person.{n}" for n in range(2)} | {f"f__Employee.{n}" for n in range(3)},
      "a type in the middle takes the types below it, not above", person)
leaf = ok(client.get("/objects/f__Employee", params={"include_subtypes": "true"}), "list Employee with subtypes")
check({row["id"] for row in leaf} == {f"f__Employee.{n}" for n in range(3)}, "a leaf type is itself only", leaf)
capped = ok(client.get("/objects/f__Party", params={"include_subtypes": "true", "limit": 4}), "list with a limit")
check(len(capped) == 4 and {row["id"] for row in capped} <= party_tree, "the limit holds over the wider set", capped)

# --- Object search -------------------------------------------------------------------------------


def search(**body):
    return ok(client.post("/object-sets/search", json={"object_type_id": "f__Party", **body}), f"search {body}")


plain = search()
check({row["id"] for row in plain["objects"]} == party_only and plain["total"] == 1, "search for Party is Party's alone", plain)
check(search(include_subtypes=False) == plain, "the flag off answers exactly as before")
wide = search(include_subtypes=True)
check({row["id"] for row in wide["objects"]} == party_tree and wide["total"] == 6 and wide["count"] == 6,
      "with it, Party, Person and Employee objects, and the total counts them", wide)
check(wide["object_type_id"] == "f__Party", "the answer still names the type asked for", wide["object_type_id"])

seen, cursor, pages = [], None, 0
while True:
    page = search(include_subtypes=True, limit=4, **({"cursor": cursor} if cursor else {}))
    check(page["total"] == 6, "every page states the same total", page["total"])
    seen.extend(row["id"] for row in page["objects"])
    pages += 1
    cursor = page["next_cursor"]
    if not cursor:
        break
check(pages == 2 and len(seen) == 6 and set(seen) == party_tree, "the cursor walks the whole set once", (pages, seen))
offset = search(include_subtypes=True, limit=4, offset=4)
check(offset["count"] == 2 and offset["next_cursor"] is None and offset["total"] == 6, "an offset counts the wider set", offset)

east = search(include_subtypes=True, filters={"properties.region": "east"})
expected_east = {f"{t}.{n}" for t in ("f__Party", "f__Person", "f__Employee") for n in range(counts[t]) if n % 2 == 0}
check({row["id"] for row in east["objects"]} == expected_east and east["total"] == len(expected_east),
      "a filter applies across the set, total included", east)
pattern = search(include_subtypes=True, filters=[{"field": "properties.name", "op": "regex", "value": "Employee"}])
check({row["id"] for row in pattern["objects"]} == {f"f__Employee.{n}" for n in range(3)} and pattern["total"] == 3,
      "and so does one evaluated outside SQL", pattern)

# --- A cycle ends --------------------------------------------------------------------------------

CYCLE = {"schema_version": 1, "package_id": "loop", "object_types": [
    {"id": "A", "display_name": "A", "properties": {"name": {"type": "string", "base_type": "string"}}, "parents": ["C"]},
    {"id": "B", "display_name": "B", "properties": {"name": {"type": "string", "base_type": "string"}}, "parents": ["A"]},
    {"id": "C", "display_name": "C", "properties": {"name": {"type": "string", "base_type": "string"}}, "parents": ["B"]}],
    "link_types": [], "action_types": []}
ok(client.post("/ontology-packages", json={"id": "loop", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Loop"}), "create a package with a cycle", 201)
publish("loop", "1.0.0", CYCLE)
ok(client.post("/ontology-packages/loop/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "l"}),
   "install it", 201)
for type_id in ("l__A", "l__B", "l__C"):
    ok(client.post("/objects", json={"id": f"{type_id}.0", "project_id": "desk", "object_type_id": type_id,
                                     "properties": {"name": type_id}}), f"create {type_id}")
looped = search(object_type_id="l__B", include_subtypes=True)
check({row["id"] for row in looped["objects"]} == {"l__A.0", "l__B.0", "l__C.0"} and looped["total"] == 3,
      "a cycle in parents ends, each type once", looped)
with SessionLocal() as db:
    check(type_hierarchy.with_subtypes(db, "l__B", "desk") == ["l__B", "l__C", "l__A"], "breadth first, each type once")
    try:
        type_hierarchy.with_subtypes(db, "f__Party", "desk", limit=2)
        refused = False
    except Exception as exc:  # noqa: BLE001
        refused = getattr(exc, "status_code", None) == 422
    check(refused, "a set wider than the bound is refused, not cut short")

# --- Upgrade, re-install, capture ----------------------------------------------------------------

flattened = {**manifest, "object_types": [{key: value for key, value in item.items() if not (item["id"] == "Employee" and key == "parents")}
                                          for item in manifest["object_types"]]}
publish("parties", "1.1.0", flattened)
ok(client.post("/ontology-packages/parties/versions/1.1.0/install", json={"target_project_id": "desk", "namespace": "f"}),
   "upgrade to a version where Employee has no parent", 201)
parents = stored_parents()
check(parents["f__Employee"] == [] and parents["f__Person"] == ["f__Party"], "an upgrade that drops a parent drops it", parents)
check({row["id"] for row in search(include_subtypes=True)["objects"]} == {"f__Party.0", "f__Person.0", "f__Person.1"},
      "and the query follows the hierarchy now installed")
publish("parties", "1.2.0", manifest)
ok(client.post("/ontology-packages/parties/versions/1.2.0/install", json={"target_project_id": "desk", "namespace": "f"}),
   "upgrade back to the full hierarchy", 201)
replay = ok(client.post("/ontology-packages/parties/versions/1.2.0/install", json={"target_project_id": "desk", "namespace": "f"}),
            "install the same version again", 201)
check(replay.get("idempotent_replay") is True and stored_parents()["f__Employee"] == ["f__Person"],
      "a re-install keeps the parents right", stored_parents())

captured = ok(client.post("/ontology-packages", json={"id": "recap", "organization_id": "acme", "owning_project_id": "desk",
                                                      "display_name": "Recap"}), "create a package to capture into", 201)
capture = ok(client.post("/ontology-packages/recap/versions/capture",
                         json={"version": "1.0.0",
                               "object_type_ids": ["f__Party", "f__Person", "f__Employee"], "action_type_ids": []}),
             "capture the installed types", 201)
recaptured = {item["id"]: item.get("parents") for item in capture["manifest"]["object_types"]}
check(recaptured == {"f__Party": None, "f__Person": ["f__Party"], "f__Employee": ["f__Person"]}
      and capture["validation"]["status"] == "PASS", "capture keeps the hierarchy among the captured types", recaptured)
partial = ok(client.post("/ontology-packages/recap/versions/capture",
                         json={"version": "1.0.1",
                               "object_type_ids": ["f__Employee"], "action_type_ids": []}), "capture a subtype alone", 201)
check("parents" not in partial["manifest"]["object_types"][0] and partial["validation"]["status"] == "PASS",
      "a parent left out of the capture is not named", partial["manifest"]["object_types"][0].get("parents"))

print(f"include subtypes: {passed} checks passed")
