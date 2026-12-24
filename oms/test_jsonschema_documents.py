"""A single document of a JSON Schema becomes its records (I71).

PLAN_MIDTERM_2026-12-24 P54. The JSON records reader took a list of root instances, or an
object of lists by type name. A configuration file is neither: it is one document of its
schema, and so are all 1,702 of SchemaStore's test files, of which 12 converted. An object that
has a key the root declares, and is not a map of type names to lists, is now read as one instance of the schema's root object, or
of the definition the root names with `$ref`. 1,463 of SchemaStore's 1,693 readable test files
now convert (13,598 records, 18,278 links); the rest name no property the root declares, or have a root of `allOf`, `anyOf` or `oneOf`,
where no one definition is the document's.

A schema with no `title` names its root after the package; `json-records --package` (the
route's `package_id`) names the records' root the same way (I76). A root that is a list of
objects is its entries' type (I77).

  python oms/test_jsonschema_documents.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'json_documents.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import ontology_interchange as oi  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


SCHEMA = {"title": "deploy", "type": "object",
          "properties": {"name": {"type": "string"}, "env": {"$ref": "#/definitions/env"},
                         "steps": {"type": "array", "items": {"$ref": "#/definitions/step"}}},
          "definitions": {"env": {"type": "object", "properties": {"region": {"type": "string"}}},
                          "step": {"type": "object", "properties": {"run": {"type": "string"}}}}}
DOCUMENT = {"name": "nightly", "env": {"region": "ca"}, "steps": [{"run": "make"}, {"run": "test"}]}

one = oi.jsonschema_instances_to_records(SCHEMA, DOCUMENT, id_prefix="d:")
check(one["counts"] == {"deploy": 1, "env": 1, "step": 2}, "one document is one root record and its nested records", one["counts"])
check(sum(one["link_counts"].values()) == 3, "with its links", one["link_counts"])
check(oi.jsonschema_instances_to_records(SCHEMA, [DOCUMENT], id_prefix="d:")["counts"] == one["counts"], "the same as a list of one")
by_type = oi.jsonschema_instances_to_records(SCHEMA, {"step": [{"run": "lint"}]}, id_prefix="d:")
check(by_type["counts"] == {"step": 1}, "an object of lists by type is still read by type", by_type["counts"])

REFERRED = {"$ref": "#/definitions/config", "definitions": {"config": {"type": "object", "properties": {"port": {"type": "integer"}}}}}
check(oi.jsonschema_instances_to_records(REFERRED, {"port": 8080})["counts"] == {"config": 1},
      "a root that names a definition with $ref is that definition")
try:
    oi.jsonschema_instances_to_records({"anyOf": [REFERRED]}, {"port": 8080})
    refused = None
except oi.InterchangeError as exc:
    refused = str(exc)
check(refused, "a root of alternatives names no one definition, and is refused as before", refused)

# Review of P54.
nested_only = oi.jsonschema_instances_to_records(SCHEMA, {"env": {"region": "us"}})
check(nested_only["counts"] == {"deploy": 1, "env": 1}, "a document of nested sections alone is a document", nested_only["counts"])
ESCAPED = {"$ref": "#/definitions/a~1b", "definitions": {"a/b": {"type": "object", "properties": {"x": {"type": "string"}}}}}
try:
    escaped = oi.jsonschema_instances_to_records(ESCAPED, {"x": "1"})["counts"]
except oi.InterchangeError as exc:
    escaped = str(exc)
check(escaped != "'x' is not an object type of this schema", "a $ref is unescaped as everywhere else", escaped)
LISTED = {"title": "cfg", "type": "object", "properties": {"env": {"type": "array", "items": {"type": "string"}}},
          "definitions": {"env": {"type": "object", "properties": {"k": {"type": "string"}}}}}
check(oi.jsonschema_instances_to_records(LISTED, {"env": ["prod", "dev"]})["counts"] == {"cfg": 1},
      "a list of values under a root property is the root's, though a definition has its name")

# I76: a schema with no title names its root after the package it was imported as, so its
# records must too, or they name a type nobody installed.
UNTITLED = {k: v for k, v in SCHEMA.items() if k != "title"}
imported = oi.import_text(json.dumps(UNTITLED), "jsonschema", package_id="deployer").manifest
check("deployer" in {item["id"] for item in imported["object_types"]}, "the root is named after the package", imported["object_types"])
named = oi.jsonschema_instances_to_records(UNTITLED, DOCUMENT, id_prefix="d:", package_id="deployer")
check(named["counts"].get("deployer") == 1, "and its records name the same type", named["counts"])
check(oi.jsonschema_instances_to_records(UNTITLED, DOCUMENT)["counts"].get("records") == 1, "without a package, as before")
routed = client.post("/ontology-packages/json/records", json={"schema": UNTITLED, "instances": DOCUMENT, "package_id": "deployer"})
check(routed.status_code == 200 and routed.json()["counts"].get("deployer") == 1, "the route takes the package", routed.text[:200])

# An enum of values of several kinds (CSS Lint's `[2, true, false]`) has no one type and is read
# as json; it was typed by its first value, and its other values failed every record (I76).
MIXED = {"title": "lint", "type": "object", "properties": {"rule": {"enum": [2, True, False]}, "level": {"enum": [1, 2.5]},
                                                          "name": {"const": "x"}}}
mixed_props = oi.import_text(json.dumps(MIXED), "jsonschema", package_id="lint").manifest["object_types"][0]["properties"]
check((mixed_props["rule"]["base_type"], mixed_props["level"]["base_type"], mixed_props["name"]["base_type"]) == ("json", "double", "string"),
      "an enum's kind is its values' one kind, or json", mixed_props)

# I77: a schema whose root is a list of objects declared in place (pre-commit's hooks file,
# S3's CORS rules) declared no type at all; each entry is now an object of the root type.
LISTED = {"title": "hooks", "type": "array", "items": {"type": "object", "required": ["id"],
                                                       "properties": {"id": {"type": "string"}, "name": {"type": "string"}}}}
listed = oi.import_text(json.dumps(LISTED), "jsonschema", package_id="hooks")
check([item["id"] for item in listed.manifest["object_types"]] == ["hooks"], "a list root is its entries' type", listed.manifest["object_types"])
check(any(note["code"] == "LIST_ROOT_READ" for note in listed.report["notes"]), "and the report says so", listed.report["notes"])
listed_rows = oi.jsonschema_instances_to_records(LISTED, [{"id": "a", "name": "A"}, {"id": "b"}], id_prefix="h:")
check(listed_rows["counts"] == {"hooks": 2}, "a list document gives one record an entry", listed_rows["counts"])
BY_REF = {"type": "array", "items": {"$ref": "#/definitions/hook"}, "definitions": {"hook": LISTED["items"]}}
check(oi.jsonschema_instances_to_records(BY_REF, [{"id": "a"}])["counts"] == {"hook": 1}, "and a list of references names their definition")

# Review 9: a root named like a definition stays a type of its own, and its records find it.
CLASH = {"title": "hook", "type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "n": {"type": "string"}}},
         "definitions": {"hook": {"type": "object", "properties": {"x": {"type": "string"}}}}}
clash_ids = sorted(item["id"] for item in oi.import_text(json.dumps(CLASH), "jsonschema", package_id="c").manifest["object_types"])
check(len(set(clash_ids)) == 2, "the root and a same-named definition are two types", clash_ids)
clash_rows = oi.jsonschema_instances_to_records(CLASH, [{"id": "a", "n": "b"}])
check(clash_rows["counts"] == {"hook_root": 1} and clash_rows["records"]["hook_root"][0].get("n") == "b", "and the records land on the root", clash_rows)
from app import runtime as runtime_rules
check(runtime_rules._constraint_errors("rule", 1, {"enum": [2, True, False]}) and not runtime_rules._constraint_errors("rule", True, {"enum": [2, True, False]}),
      "1 is not true in an enum", runtime_rules._constraint_errors("rule", 1, {"enum": [2, True, False]}))
from app import ontology_registry as registry
check("type" not in registry._json_property({"base_type": "json", "enum": [2, True, False]}), "a json enum exports without a type")

response = client.post("/ontology-packages/json/records", json={"schema": SCHEMA, "instances": DOCUMENT, "id_prefix": "d:"})
check(response.status_code == 200 and response.json()["counts"] == one["counts"], "the route takes one document", response.text[:300])

print(f"test_jsonschema_documents: {passed} checks passed")
