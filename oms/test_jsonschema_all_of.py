"""An object schema composed with allOf is one object type (I72).

PLAN_MIDTERM_2026-12-24 P55. JSON Schema writes one type extending another as
`allOf: [{"$ref": "#/definitions/Base"}, {"properties": {...}}]`, and many generators write a
reference that has a description of its own as `allOf: [{"$ref": ...}]`. The JSON Schema reader
read neither: a composed definition had no properties of its own, so it was not an object type,
and a property wrapped this way was not a link. Now the parts' properties and required keys are
the type's, the definitions it extends are its `parents` (so the export writes what it inherits
once, I52), and a one-part `allOf` reference is the reference. SchemaStore: 14,269 types from its
1,072 schemas (13,371 before), 1,069 of which read back from their export unchanged; the other
three (Renovate's, 15 MB of Turtle each) are over the 5 MB a file may be. Its test files that
convert to records: 1,544 of 1,693 (1,463 before).

  python oms/test_jsonschema_all_of.py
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


SCHEMA = {
    "title": "fleet", "type": "object",
    "properties": {"vehicles": {"type": "array", "items": {"$ref": "#/definitions/Truck"}},
                   "depot": {"allOf": [{"$ref": "#/definitions/Depot"}], "description": "where the fleet parks"}},
    "definitions": {
        "Vehicle": {"type": "object", "properties": {"plate": {"type": "string"}, "year": {"type": "integer"}}, "required": ["plate"]},
        "Truck": {"allOf": [{"$ref": "#/definitions/Vehicle"},
                            {"type": "object", "properties": {"axles": {"type": "integer"}}, "required": ["axles"]},
                            {"not": {"required": ["wings"]}}]},
        "Depot": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}
result = oi.import_text(json.dumps(SCHEMA), "jsonschema", package_id="fleet")
types = {item["id"]: item for item in result.manifest["object_types"]}
truck = types.get("Truck")
check(truck is not None and {"plate", "year", "axles"} <= set(truck["properties"]), "a composed definition is an object type with every part's properties", types.keys())
check(truck["properties"]["plate"]["required"] and truck["properties"]["axles"]["required"] and not truck["properties"]["year"]["required"],
      "and every part's required keys", truck["properties"])
check(truck.get("parents") == ["Vehicle"], "the definition it extends is its parent", truck.get("parents"))
links = {link["id"]: link for link in result.manifest["link_types"]}
check(links.get("vehicles", {}).get("target_object_type_id") == "Truck", "a list of the composed type is a link to it", links)
check(links.get("depot", {}).get("target_object_type_id") == "Depot", "a one-part allOf reference is a link", links)

turtle = oi.export_manifest(result.manifest, package_id="fleet", version="1.0.0", fmt="turtle")
back = oi.import_text(turtle, "turtle", package_id="fleet").manifest
check(back["object_types"] == result.manifest["object_types"] and back["link_types"] == result.manifest["link_types"],
      "the export reads back unchanged", None)
check(turtle.count("fleet:1.0.0:Vehicle-plate") + turtle.count("Vehicle-plate") >= 1 and "Truck-plate" not in turtle,
      "the inherited property is written once, on the parent", None)

records = oi.jsonschema_instances_to_records(SCHEMA, {"vehicles": [{"plate": "BC-1", "axles": 3}], "depot": {"city": "Surrey"}}, id_prefix="f:")
check(records["counts"] == {"fleet": 1, "Truck": 1, "Depot": 1} and sum(records["link_counts"].values()) == 2,
      "a document of the composed types is its records", records["counts"])
ROOT = {"allOf": [{"$ref": "#/definitions/Vehicle"}], "title": "car", "definitions": SCHEMA["definitions"]}
check(oi.jsonschema_instances_to_records(ROOT, {"plate": "X"})["counts"] == {"car": 1}, "a root composed with allOf takes one document")

# Review of P55.
import time  # noqa: E402
chain = {f"D{i}": {"allOf": [{"$ref": f"#/definitions/D{i + 1}"}, {"$ref": f"#/definitions/D{i + 1}"}]} for i in range(40)}
chain["D40"] = {"type": "object", "properties": {"x": {"type": "string"}}}
started = time.perf_counter()
deep = oi.import_text(json.dumps({"definitions": chain}), "jsonschema", package_id="deep").manifest
check(time.perf_counter() - started < 3 and len(deep["object_types"]) == 41, "a definition reached by many paths is flattened once",
      time.perf_counter() - started)
try:
    odd = oi.import_text(json.dumps({"definitions": {"A": {"allOf": [{"properties": {"a": {"type": "string"}}, "required": True}]},
                                                     "B": {"type": "object", "properties": {"b": {"type": "string"}}, "required": "b"}}}),
                         "jsonschema", package_id="odd").manifest
    odd_types = {item["id"]: item for item in odd["object_types"]}
except TypeError as exc:
    odd_types = str(exc)
check(isinstance(odd_types, dict) and not odd_types["A"]["properties"]["a"]["required"],
      "a `required` that is not a list is no list of keys, and no error", odd_types)
aliased = oi.import_text(json.dumps({"definitions": {"Base": {"type": "object", "properties": {"b": {"type": "string"}}},
                                                     "Alias": {"$ref": "#/definitions/Base"},
                                                     "Child": {"allOf": [{"$ref": "#/definitions/Alias"}, {"properties": {"c": {"type": "string"}}}]}}}),
                         "jsonschema", package_id="alias").manifest
child = next(item for item in aliased["object_types"] if item["id"] == "Child")
check({"b", "c"} <= set(child["properties"]),
      "a part that names an alias of a definition is that definition", child["properties"])
listed = oi.import_text(json.dumps({"title": "r", "type": "object", "properties": {"xs": {"type": "array", "items": {"allOf": [{"$ref": "#/definitions/X"}]}}},
                                    "definitions": {"X": {"type": "object", "properties": {"k": {"type": "string"}}}}}),
                        "jsonschema", package_id="items").manifest
check([(link["id"], link["cardinality"]) for link in listed["link_types"]] == [("xs", "MANY_TO_MANY")], "a list of one-part allOf references is a link",
      listed["link_types"])

# I78: a reference beside properties of its own is read as both (JSON Schema 2019-09 and
# later); before, the referenced definition's properties were lost, and so was every value of
# them in a document (Probot stale's configuration file).
BESIDE = {"type": "object", "$ref": "#/definitions/configuration",
          "properties": {"pulls": {"$ref": "#/definitions/configuration"}},
          "definitions": {"configuration": {"type": "object", "properties": {"daysUntilStale": {"type": "integer"},
                                                                              "staleLabel": {"type": "string"}}}}}
beside = oi.import_text(json.dumps(BESIDE), "jsonschema", package_id="stale").manifest
root_type = next(item for item in beside["object_types"] if item["id"] == "stale")
check({"daysUntilStale", "staleLabel"} <= set(root_type["properties"]), "the root has the referenced definition's properties", root_type["properties"])
check(any(link["id"] == "pulls" for link in beside["link_types"]), "and keeps its own, here a link", beside["link_types"])
beside_rows = oi.jsonschema_instances_to_records(BESIDE, {"daysUntilStale": 60, "staleLabel": "wontfix", "pulls": {"daysUntilStale": 30}},
                                                 package_id="stale")
check(beside_rows["counts"] == {"stale": 1, "configuration": 1} and beside_rows["records"]["stale"][0]["daysUntilStale"] == 60,
      "and a configuration file of it reads", beside_rows)
LOOP = {"definitions": {"a": {"$ref": "#/definitions/a", "properties": {"x": {"type": "string"}}}}}
check([item["id"] for item in oi.import_text(json.dumps(LOOP), "jsonschema", package_id="l").manifest["object_types"]] == ["a"],
      "a definition that names itself beside its properties still ends")

print(f"test_jsonschema_all_of: {passed} checks passed")
