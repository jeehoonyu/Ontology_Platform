"""An OpenAPI document's schemas are a model (I73).

PLAN_MIDTERM_2026-12-24 P56. A service's API is usually described as OpenAPI, whose schemas
live under `components.schemas` and are referred to as `#/components/schemas/<name>`. The JSON
Schema reader looked only in `definitions` and `$defs`, so an OpenAPI document gave nothing.
It now reads `components.schemas` as definitions, follows those references, and takes OpenAPI
3.0's `nullable: true` as "may be null". The platform's own API (OpenAPI 3.1, 744 schemas, 1.9
MB) imports in 0.1 s as 744 types and 61 links, and its Turtle export reads back unchanged.

An API that declares its request and response bodies inline in each operation, with no
`components.schemas`, gets a type for each, named after the operation (I75). Most OpenAPI
documents are YAML; the CLI reads a `.yaml` or `.yml` file as the JSON it holds,
with YAML's safe loader (I74).

  python oms/test_openapi_schemas.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'openapi.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import ontology_interchange as oi  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


API = {"openapi": "3.0.3", "info": {"title": "orders", "version": "1"}, "paths": {},
       "components": {"schemas": {
           "Customer": {"type": "object", "properties": {"id": {"type": "string"}, "email": {"type": "string", "nullable": True}},
                        "required": ["id", "email"]},
           "Order": {"type": "object", "properties": {"id": {"type": "string"}, "total": {"type": "number"},
                                                      "customer": {"$ref": "#/components/schemas/Customer"},
                                                      "lines": {"type": "array", "items": {"$ref": "#/components/schemas/Line"}}},
                     "required": ["id", "total"]},
           "Line": {"type": "object", "properties": {"sku": {"type": "string"}, "qty": {"type": "integer"}}},
       }}}
result = oi.import_text(json.dumps(API), "jsonschema", package_id="orders")
types = {item["id"]: item for item in result.manifest["object_types"]}
check(set(types) == {"Customer", "Order", "Line"}, "each schema is a type", set(types))
links = {(link["id"], link["target_object_type_id"], link["cardinality"]) for link in result.manifest["link_types"]}
check(links == {("customer", "Customer", "MANY_TO_ONE"), ("lines", "Line", "MANY_TO_MANY")},
      "references to components.schemas are links", links)
check(types["Customer"]["properties"]["email"]["required"] is False and types["Order"]["properties"]["total"]["required"] is True,
      "nullable: true is not required, as a null type is", types["Customer"]["properties"])
records = oi.jsonschema_instances_to_records(API, {"Order": [{"id": "o1", "total": 9.5, "customer": {"id": "c1", "email": None},
                                                             "lines": [{"sku": "A", "qty": 2}]}]}, id_prefix="x:")
check(records["counts"] == {"Order": 1, "Customer": 1, "Line": 1} and sum(records["link_counts"].values()) == 2,
      "the API's data are its records", records["counts"])
back = oi.import_text(oi.export_manifest(result.manifest, package_id="orders", version="1.0.0", fmt="turtle"), "turtle",
                      package_id="orders").manifest
check(back["object_types"] == result.manifest["object_types"] and back["link_types"] == result.manifest["link_types"],
      "and the export reads back unchanged")

# I75: an API that declares its bodies inline in each operation, with no components.schemas.
INLINE = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "paths": {
    "/tickets": {"post": {"operationId": "createTicket",
                          "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"title": {"type": "string"}}}}}},
                          "responses": {"201": {"content": {"application/json": {"schema": {"type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}}}}}}},
                 "get": {"operationId": "listTickets",
                         "responses": {"200": {"content": {"application/json": {"schema": {"type": "array", "items": {
                             "type": "object", "properties": {"id": {"type": "string"}, "title": {"type": "string"}}}}}}}}}},
    "/health": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"type": "string"}}}}}}}}}
inline = oi.import_text(json.dumps(INLINE), "jsonschema", package_id="t")
inline_types = sorted(item["id"] for item in inline.manifest["object_types"])
check(inline_types == ["createTicketRequest", "listTicketsResponse"], "inline bodies are types named after their operations, a list's "
      "items alike, and the same body twice one type", inline_types)
check(any(note["code"] == "OPERATION_BODIES_READ" for note in inline.report["notes"]), "and the report says so", inline.report["notes"])
check(not oi.import_text(json.dumps({"paths": INLINE["paths"]}), "jsonschema", package_id="x").manifest["object_types"],
      "a document that is not OpenAPI is not read for operations")
SWAGGER = {"swagger": "2.0", "info": {"title": "s", "version": "1"}, "paths": {"/a": {"post": {"operationId": "makeA", "parameters": [
    {"in": "body", "name": "body", "schema": {"type": "object", "properties": {"n": {"type": "integer"}}}}], "responses": {"200": {"description": "ok"}}}}}}
check([item["id"] for item in oi.import_text(json.dumps(SWAGGER), "jsonschema", package_id="s").manifest["object_types"]] == ["makeARequest"],
      "a Swagger 2.0 body parameter likewise")

# I74: most OpenAPI documents are YAML. The CLI reads a .yaml or .yml file as the JSON it holds,
# with YAML's safe loader, and imports it as a JSON Schema.


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:800]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


spec = Path(tmpdir.name) / "orders.yaml"
spec.write_text(yaml.safe_dump(API), encoding="utf-8")
installed = cli("add-model", "--input", str(spec), "--package", "orders", "--version", "1.0.0", "--project", "default", "--namespace", "ord")
check(not installed.get("failed") and any(step.get("step") == "install" for step in installed["steps"]), "a YAML OpenAPI document installs", installed)
types_now = {row["id"] for row in client.get("/object-types?project_id=default").json()}
check({"ord__Customer", "ord__Order", "ord__Line"} <= types_now, "with its schemas as types", sorted(types_now))
unsafe = Path(tmpdir.name) / "unsafe.yaml"
unsafe.write_text("!!python/object/apply:os.system ['echo no']\n", encoding="utf-8")
try:
    cli("add-model", "--input", str(unsafe), "--package", "unsafe", "--version", "1.0.0", "--project", "default", "--namespace", "un")
    refused = None
except RuntimeError as exc:
    refused = str(exc)
check(refused and "not valid YAML" in refused, "a YAML tag that would run code is refused, not run", refused)

# Review of P57 and P58.
values = Path(tmpdir.name) / "values.yaml"
values.write_text("a:\n  2024-01-01: x\nb: 2019-01-01 10:00:60\nc: [NO, ON, yes, off, true, False]\n", encoding="utf-8")
check(json.loads(ontology_cli._read_text(values)) == {"a": {"2024-01-01": "x"}, "b": "2019-01-01 10:00:60",
                                                       "c": ["NO", "ON", "yes", "off", True, False]},
      "YAML is read as YAML 1.2 reads it: dates stay text, and only true and false are booleans", ontology_cli._read_text(values))
bomb = Path(tmpdir.name) / "bomb.yaml"
bomb.write_text("\n".join(["l0: &l0 [x, x, x, x, x, x, x, x, x, x]"] +
                          [f"l{i}: &l{i} [" + ", ".join([f"*l{i - 1}"] * 10) + "]" for i in range(1, 9)]) + "\n", encoding="utf-8")
for name, text, expected in (("bomb.yaml", None, "aliases are written out"), ("loop.yaml", "a: &x [*x]\n", "refers to itself")):
    target = bomb if text is None else Path(tmpdir.name) / name
    if text is not None:
        target.write_text(text, encoding="utf-8")
    try:
        ontology_cli._read_text(target)
        message = None
    except RuntimeError as exc:
        message = str(exc)
    check(message and expected in message, f"{name}: refused before it is written out", message)
check(ontology_cli._rdf_format(Path("model.yaml"), None) == "turtle", "an export to a .yaml name is still Turtle")
odd = {"openapi": "3.0.0", "paths": {"/x": {"get": {"parameters": 5, "responses": {}}}}}
check(oi.import_text(json.dumps(odd), "jsonschema", package_id="odd").manifest["object_types"] == [], "parameters that are not a list are none")
kept = {"openapi": "3.0.0", "components": {"schemas": {"xRequest": {"type": "string", "enum": ["a"]}}},
        "paths": {"/x": {"post": {"operationId": "x", "requestBody": {"content": {"application/json": {"schema": {
            "type": "object", "properties": {"n": {"type": "string"}}}}}}, "responses": {}}}}}
check(not any(note["code"] == "OPERATION_BODIES_READ" for note in oi.import_text(json.dumps(kept), "jsonschema", package_id="k").report["notes"]),
      "a body whose name a schema already has is not reported as read")

print(f"test_openapi_schemas: {passed} checks passed")
