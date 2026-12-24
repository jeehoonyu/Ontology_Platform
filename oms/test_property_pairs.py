"""A property can state a rule against another property of the same object (I33).

PLAN_MIDTERM_2026-12-24 P17. SHACL's property pair constraints (sh:lessThan,
sh:lessThanOrEquals, sh:equals, sh:disjoint) had no form here: "a lease ends after it starts"
could not be said, and an import dropped it with a note. A property now names the other one
under `less_than`, `less_than_or_equals`, `equals` or `disjoint`, with SHACL's meanings, at a
write, in the health run and its SHACL report, in the SHACL export and import, in package
validation and in the version diff. Renaming the other property carries the rule along, and
archiving it is refused while a rule names it.

  python oms/test_property_pairs.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_pairs.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_interchange as oi, ontology_package_diff as pd, property_pairs as pp  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


# --- 1. The meanings, SHACL's ---------------------------------------------------------------------

check(pp.failures("a", "less_than", 1, 2, "b") == [] and pp.failures("a", "less_than", 2, 2, "b"), "numbers: 2 is not less than 2")
check(pp.failures("a", "less_than_or_equals", 2, 2, "b") == [] and pp.failures("a", "less_than_or_equals", 3, 2, "b"),
      "less_than_or_equals admits equal values")
check(pp.failures("a", "less_than", "2026-01-31", "2026-02-01", "b") == [], "dates compare as dates")
check(pp.failures("a", "less_than", "2026-01-31T23:00:00-05:00", "2026-02-01T03:00:00Z", "b"),
      "date-times compare as instants: 23:00 at -05:00 is 04:00 UTC, after 03:00", pp.failures("a", "less_than", "2026-01-31T23:00:00-05:00", "2026-02-01T03:00:00Z", "b"))
check(pp.failures("a", "less_than", "2026-01-31T10:00:00", "2026-02-01T03:00:00Z", "b") == ["Property 'a' cannot be compared with 'b'"],
      "a date-time with a time zone and one without cannot be ordered, which SHACL counts as a failure")
check(pp.failures("a", "less_than", 1, "2", "b") and pp.failures("a", "less_than", True, 2, "b"), "a number and text cannot be compared")
check(pp.failures("a", "less_than", "apple", "banana", "b") == [], "other text compares as text")
check(pp.failures("a", "less_than", [1, 2], [3, 4], "b") == [] and pp.failures("a", "less_than", [1, 5], [3, 4], "b"),
      "lists: every value must be less than every other value")
check(pp.failures("a", "equals", ["x", "y"], ["y", "x"], "b") == [] and pp.failures("a", "equals", "x", "y", "b"), "equals compares sets")
check(pp.failures("a", "disjoint", ["x"], ["y"], "b") == [] and pp.failures("a", "disjoint", ["x", "y"], "y", "b"), "disjoint")
check(pp.failures("a", "equals", True, 1, "b") and pp.failures("a", "disjoint", [True], [1], "b") == [],
      "true and 1 are different values, though Python takes them as equal")
check(pp.failures("a", "less_than", 5, None, "b") == [] and pp.failures("a", "less_than", None, 1, "b") == [],
      "a rule is checked only when both properties hold a value")

# --- 2. Declared, and enforced on write --------------------------------------------------------------

ok(client.post("/object-types", json={"id": "lease", "project_id": "default", "display_name": "Lease",
                                      "properties": {"code": {"type": "string"}}}), "create a type")
ok(client.post("/ontology/object-types/lease/properties", json={"name": "endDate", "base_type": "date"}), "add endDate")
for body, words in (({"name": "startDate", "base_type": "date", "less_than": "ends"}, "does not have"),
                    ({"name": "startDate", "base_type": "date", "less_than": "startDate"}, "itself")):
    refused = ok(client.post("/ontology/object-types/lease/properties", json=body), f"refused: {body}", 422)
    check(words in json.dumps(refused), "and the refusal says why", refused)
with SessionLocal() as db:
    db.add(models.ObjectInstance(id="l_stored", project_id="default", object_type_id="lease",
                                 properties={"code": "l_stored", "startDate": "2026-05-01", "endDate": "2026-04-01"},
                                 created_at=0, updated_at=0))
    db.commit()
state = ok(client.post("/ontology/object-types/lease/properties", json={"name": "startDate", "base_type": "date", "less_than": "endDate"}),
           "I33: a property declares that it is less than another")
full = ok(client.get("/ontology/object-types/lease/full"), "read the type")
stored = (full.get("profile") or {}).get("properties") or full["base_properties"]
check(stored["startDate"].get("less_than") == "endDate", "the type stores the rule", stored["startDate"])
rows = {row["name"]: row for row in state["cards"]["properties"]["rows"]}
check(rows.get("startDate", {}).get("less_than") == "endDate", "and lists it with the property", rows.get("startDate"))


def write(object_id, properties, expect):
    return ok(client.post("/objects", json={"id": object_id, "project_id": "default", "object_type_id": "lease",
                                            "properties": {"code": object_id, **properties}}), f"write {properties}", expect)


refused = write("l_bad", {"startDate": "2026-06-01", "endDate": "2026-06-01"}, 422)
check("startDate" in json.dumps(refused) and "endDate" in json.dumps(refused), "a lease that ends as it starts is refused", refused)
write("l_ok", {"startDate": "2026-06-01", "endDate": "2026-06-02"}, 200)
write("l_open", {"startDate": "2026-06-01"}, 200)

# --- 3. The health run counts stored objects that break it ------------------------------------------

run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "lease"}), "run the health check")
finding = next(item for item in run["findings"] if item["code"] == "VALUE_RULE_VIOLATION")
check("startDate (less_than): 1" in finding["detail"], "I33: the health run counts the stored lease that ends before it starts", finding["detail"])
report = ok(client.get(f"/ontology/health/runs/{run['id']}/validation-report"), "read the SHACL validation report")
check("sh:LessThanConstraintComponent" in json.dumps(report), "and the report names SHACL's component")

# --- 4. Renaming the other property carries the rule; archiving it is refused ----------------------

ok(client.patch("/ontology/object-types/lease/properties/endDate", json={"name": "finish"}), "rename endDate")
full = ok(client.get("/ontology/object-types/lease/full"), "read the type again")
stored = (full.get("profile") or {}).get("properties") or full["base_properties"]
check(stored["startDate"].get("less_than") == "finish", "the rule follows the renamed property", stored["startDate"])
refused = ok(client.delete("/ontology/object-types/lease/properties/finish"), "archiving a property a rule names", 422)
check("startDate" in json.dumps(refused), "is refused, naming the rule", refused)
ok(client.patch("/ontology/object-types/lease/properties/startDate", json={"less_than_or_equals": "finish"}),
   "a second rule on the same property")
ok(client.post("/ontology/object-types/lease/properties", json={"name": "rent", "base_type": "double"}), "add a number")
refused = ok(client.post("/ontology/object-types/lease/properties", json={"name": "signed", "base_type": "date", "less_than": "rent"}),
             "a date ordered against a number", 422)
check("cannot be ordered" in json.dumps(refused), "is refused when declared, since every object holding both would be refused", refused)
refused = ok(client.patch("/ontology/object-types/lease/properties/finish", json={"base_type": "double"}),
             "changing the named property to a kind that cannot be ordered", 422)
check("startDate" in json.dumps(refused), "is refused too, naming the rule that orders against it", refused)
ok(client.post("/ontology/object-types/lease/properties", json={"name": "deposit", "base_type": "integer", "less_than_or_equals": "rent"}),
   "an integer ordered against a double is fine")

# --- 5. SHACL export and import ----------------------------------------------------------------------

manifest = {"schema_version": 1, "package_id": "leases", "object_types": [
    {"id": "Lease", "display_name": "Lease", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True},
                    "start": {"type": "string", "base_type": "date", "less_than": "end"},
                    "end": {"type": "string", "base_type": "date"},
                    "tags": {"type": "array", "base_type": "array", "disjoint": "code"}}}]}
turtle = oi.export_manifest(manifest, package_id="leases", version="1.0.0", fmt="turtle")
check("sh:lessThan pkg:Lease-end" in turtle and "sh:disjoint pkg:Lease-code" in turtle, "the SHACL export states the rules", turtle)
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
result = oi.triples_to_manifest(standard, package_id="leases")
properties = result.manifest["object_types"][0]["properties"]
check(properties["start"].get("less_than") == "end" and properties["tags"].get("disjoint") == "code",
      "a reader of the standard triples alone gets them back", properties)
check(not any(note["code"] == "CONSTRAINT_NOT_CARRIED" for note in result.report["notes"]), "and nothing is reported dropped", result.report["notes"])
foreign = """@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/hr#> .
ex:Employment a sh:NodeShape ; sh:targetClass ex:Employment ;
  sh:property [ sh:path ex:hired ; sh:datatype xsd:date ; sh:lessThanOrEquals ex:left ] ,
              [ sh:path ex:left ; sh:datatype xsd:date ] ,
              [ sh:path ex:grade ; sh:datatype xsd:string ; sh:equals ex:elsewhere ] .
"""
result = oi.import_text(foreign, "turtle", package_id="hr")
properties = result.manifest["object_types"][0]["properties"]
check(properties["hired"].get("less_than_or_equals") == "left", "a rule naming a property declared after it is read", properties["hired"])
check("equals" not in properties["grade"] and any(note["code"] == "CONSTRAINT_NOT_CARRIED" and "elsewhere" in note["message"]
                                                   for note in result.report["notes"]),
      "one naming a property the class does not have is reported and left out", result.report["notes"])

# --- 6. Package validation and the version diff -----------------------------------------------------

broken = json.loads(json.dumps(manifest))
broken["object_types"][0]["properties"]["start"]["less_than"] = "ending"
ok(client.post("/ontology-packages", json={"id": "leases", "organization_id": "default", "owning_project_id": "default",
                                          "display_name": "Leases"}), "create a package", 201)
ok(client.post("/ontology-packages/leases/versions", json={"version": "0.1.0", "manifest": broken}), "add a version naming a missing property", 201)
validation = ok(client.post("/ontology-packages/leases/versions/0.1.0/validate", json={}), "validate it")
check(validation["status"] != "PASS" and "ending" in json.dumps(validation["issues"]), "package validation refuses it", validation)
without = json.loads(json.dumps(manifest))
del without["object_types"][0]["properties"]["start"]["less_than"]
check(pd.diff_manifests(without, manifest)["breaking"] is True, "adding a pair rule is breaking")
check(pd.diff_manifests(manifest, without)["breaking"] is False, "removing one is not")

print(f"property pairs: {passed} checks passed")
