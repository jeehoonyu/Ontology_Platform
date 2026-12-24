"""An OpenAPI document's schemas are a model (I73).

PLAN_MIDTERM_2026-12-24 P56. A service's API is usually described as OpenAPI, whose schemas
live under `components.schemas` and are referred to as `#/components/schemas/<name>`. The JSON
Schema reader looked only in `definitions` and `$defs`, so an OpenAPI document gave nothing.
It now reads `components.schemas` as definitions, follows those references, and takes OpenAPI
3.0's `nullable: true` as "may be null". The platform's own API (OpenAPI 3.1, 744 schemas, 1.9
MB) imports in 0.1 s as 744 types and 61 links, and its Turtle export reads back unchanged.

  python oms/test_openapi_schemas.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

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

print(f"test_openapi_schemas: {passed} checks passed")
