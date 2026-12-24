"""A single document of a JSON Schema becomes its records (I71).

PLAN_MIDTERM_2026-12-24 P54. The JSON records reader took a list of root instances, or an
object of lists by type name. A configuration file is neither: it is one document of its
schema, and so are all 1,702 of SchemaStore's test files, of which 12 converted. An object that
has a key the root declares, and is not a map of type names to lists, is now read as one instance of the schema's root object, or
of the definition the root names with `$ref`. 1,463 of SchemaStore's 1,693 readable test files
now convert (13,598 records, 18,278 links); the rest name no property the root declares, or have a root of `allOf`, `anyOf` or `oneOf`,
where no one definition is the document's.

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

response = client.post("/ontology-packages/json/records", json={"schema": SCHEMA, "instances": DOCUMENT, "id_prefix": "d:"})
check(response.status_code == 200 and response.json()["counts"] == one["counts"], "the route takes one document", response.text[:300])

print(f"test_jsonschema_documents: {passed} checks passed")
