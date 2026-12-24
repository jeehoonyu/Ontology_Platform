"""A property can state a strict bound, as SHACL and JSON Schema can (I26).

PLAN_MIDTERM_2026-12-24 P11. `sh:minExclusive` and JSON Schema's `exclusiveMinimum` ("a price
above zero") had no form here: an import reported them as not carried and dropped them, so a
zero price passed. A property now declares `exclusive_minimum` / `exclusive_maximum`, and the
same meaning holds at every place a bound is read: a write, the health run and its SHACL
report, the SHACL and JSON Schema exports, the imports, and the version diff.

  python oms/test_exclusive_bounds.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'exclusive_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_interchange as oi, ontology_package_diff as pd  # noqa: E402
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


# --- 1. Declared, and enforced on write ------------------------------------------------------------

ok(client.post("/object-types", json={"id": "quote", "project_id": "default", "display_name": "Quote",
                                      "properties": {"code": {"type": "string"}}}), "create a type")
ok(client.post("/ontology/object-types/quote/properties", json={"name": "price", "base_type": "double", "exclusive_minimum": 0}),
   "I26: a property declares a strict lower bound")
state = ok(client.post("/ontology/object-types/quote/properties", json={"name": "share", "base_type": "double",
                                                                        "minimum": 0, "exclusive_maximum": 1}), "and a strict upper one")
refused = ok(client.post("/ontology/object-types/quote/properties", json={"name": "odd", "base_type": "double",
                                                                          "exclusive_minimum": 5, "maximum": 5}),
             "bounds no value can meet are refused", 422)
check("no value can meet" in json.dumps(refused), "and the refusal says why", refused)
full = ok(client.get("/ontology/object-types/quote/full"), "read the type")
stored = (full.get("profile") or {}).get("properties") or full["base_properties"]
check(stored["price"]["exclusive_minimum"] == 0 and stored["share"]["exclusive_maximum"] == 1, "the type stores them", stored)


def write(object_id, properties, expect):
    return ok(client.post("/objects", json={"id": object_id, "project_id": "default", "object_type_id": "quote",
                                            "properties": {"code": object_id, **properties}}), f"write {properties}", expect)


write("q_zero", {"price": 0}, 422)
write("q_one", {"share": 1}, 422)
write("q_ok", {"price": 0.01, "share": 0.999}, 200)
write("q_edge", {"share": 0}, 200)  # the inclusive bound still admits its own value

# --- 2. The health run counts stored values that break them ------------------------------------------

with SessionLocal() as db:
    db.add(models.ObjectInstance(id="q_stored", project_id="default", object_type_id="quote",
                                 properties={"code": "q_stored", "price": 0, "share": 1}, created_at=0, updated_at=0))
    db.commit()
run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "quote"}), "run the health check")
finding = next(item for item in run["findings"] if item["code"] == "VALUE_RULE_VIOLATION")
check("price (exclusive_minimum): 1" in finding["detail"] and "share (exclusive_maximum): 1" in finding["detail"],
      "I26: the health run counts a value at the strict bound", finding["detail"])
report = ok(client.get(f"/ontology/health/runs/{run['id']}/validation-report"), "read the SHACL validation report")
components = {json.dumps(item.get("sh:sourceConstraintComponent")) for item in report.get("sh:result", [])}
components = {name for name in ("sh:MinExclusiveConstraintComponent", "sh:MaxExclusiveConstraintComponent")
              if any(name in component for component in components)}
check({"sh:MinExclusiveConstraintComponent", "sh:MaxExclusiveConstraintComponent"} <= components,
      "and the SHACL report names the exclusive constraint components", components)

# --- 3. Exports and imports ------------------------------------------------------------------------

manifest = {"schema_version": 1, "package_id": "prices", "object_types": [
    {"id": "Quote", "display_name": "Quote", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True},
                    "price": {"type": "number", "base_type": "double", "exclusive_minimum": 0},
                    "share": {"type": "number", "base_type": "double", "minimum": 0, "exclusive_maximum": 1}}}]}
turtle = oi.export_manifest(manifest, package_id="prices", version="1.0.0", fmt="turtle")
check("sh:minExclusive 0" in turtle and "sh:maxExclusive 1" in turtle, "the SHACL export states them", turtle)
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
properties = oi.triples_to_manifest(standard, package_id="prices").manifest["object_types"][0]["properties"]
check(properties["price"].get("exclusive_minimum") == 0 and "minimum" not in properties["price"]
      and properties["share"].get("exclusive_maximum") == 1 and properties["share"].get("minimum") == 0,
      "a reader of the standard triples alone gets them back", properties)
schema = {"$defs": {"Quote": {"type": "object", "required": ["code"], "properties": {
    "code": {"type": "string"},
    "price": {"type": "number", "exclusiveMinimum": 0},
    "legacy": {"type": "number", "minimum": 10, "exclusiveMinimum": True}}}}, "$ref": "#/$defs/Quote"}
imported = oi.import_text(json.dumps(schema), "jsonschema", package_id="prices").manifest["object_types"][0]["properties"]
check(imported["price"].get("exclusive_minimum") == 0, "JSON Schema's exclusiveMinimum is carried", imported["price"])
check(imported["legacy"].get("exclusive_minimum") == 10 and "minimum" not in imported["legacy"],
      "and so is draft 4's boolean form", imported["legacy"])

# --- 4. The version diff -----------------------------------------------------------------------------

tighter = json.loads(json.dumps(manifest))
tighter["object_types"][0]["properties"]["price"]["exclusive_minimum"] = 1
looser = json.loads(json.dumps(manifest))
looser["object_types"][0]["properties"]["share"]["exclusive_maximum"] = 2
check(pd.diff_manifests(manifest, tighter)["breaking"] is True, "a higher strict minimum is breaking")
check(pd.diff_manifests(manifest, looser)["breaking"] is False, "a higher strict maximum is not")

print(f"exclusive bounds: {passed} checks passed")
