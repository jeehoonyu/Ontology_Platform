"""A link type with an object type's id exports under its own IRI (I70).

PLAN_MIDTERM_2026-12-24 P53. A JSON Schema often has a property and the definition it points to
under one name (`"env": {"$ref": "#/definitions/env"}`), so the manifest has an object type
`env` and a link type `env`. Both were exported under the IRI `<package>env`, which then was a
class and a property at once, and reading the export back lost the class: 107 of SchemaStore's
1,077 schemas (1,072 imported; five are over 5 MB) did not round-trip. Such a link is now
`<package>_link.<id>`; every other IRI is as before, and the object export uses the same one. All
1,072 now read back to the same manifest.

  python oms/test_link_iri_collision.py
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


SCHEMA = {"title": "build", "type": "object",
          "properties": {"name": {"type": "string"}, "env": {"$ref": "#/definitions/env"}},
          "definitions": {"env": {"type": "object", "properties": {"region": {"type": "string"}}}}}
manifest = oi.import_text(json.dumps(SCHEMA), "jsonschema", package_id="build").manifest
type_ids = {item["id"] for item in manifest["object_types"]}
link_ids = {item["id"] for item in manifest["link_types"]}
check("env" in type_ids and "env" in link_ids, "the schema gives a type and a link of one name", (type_ids, link_ids))
for fmt in ("turtle", "rdfxml", "jsonld"):
    text = oi.export_manifest(manifest, package_id="build", version="1.0.0", fmt=fmt)
    back = oi.import_text(text, fmt, package_id="build").manifest
    check(back["object_types"] == manifest["object_types"] and back["link_types"] == manifest["link_types"],
          f"{fmt}: the type and the link both read back", ([item["id"] for item in back["object_types"]], back["link_types"]))
turtle = oi.export_manifest(manifest, package_id="build", version="1.0.0", fmt="turtle")
check("_link.env" in turtle, "the link has its own IRI", None)
plain = dict(manifest, link_types=[dict(item, id="usesEnv") for item in manifest["link_types"]])
check("_link.usesEnv" not in oi.export_manifest(plain, package_id="build", version="1.0.0", fmt="turtle"),
      "a link whose id no type has keeps its IRI as before")

# The object export writes the link under the same IRI, and records read it back as that link.
build_type = next(item["id"] for item in manifest["object_types"] if item["id"] != "env")
objects = [("b1", f"bd__{build_type}", {"id": "b1", "name": "nightly"}), ("e1", "bd__env", {"id": "e1", "region": "ca"})]
exported = oi.export_objects(manifest, package_id="build", version="1.0.0", namespace="bd", objects=objects,
                             links=[("bd__env", "b1", "e1")], fmt="turtle")
records = oi.triples_to_records(oi.parse_turtle(exported), model=oi.parse_turtle(turtle))
check(records["links"] == {"env": [{"source_id": "b1", "target_id": "e1"}]}, "the exported link reads back as the link", records["links"])
build_row = records["records"][build_type][0]
check(build_row.get("env") == "e1" and "link_env" not in build_row, "and the record holds it under the link's id", build_row)
# A reference row of a type named `link` with the key `env` would have had the IRI `link.env`.
with_rows = dict(manifest, object_types=manifest["object_types"] + [{"id": "link", "display_name": "link", "primary_key": "id",
                                                                     "properties": {"id": {"type": "string", "required": True}}}],
                 reference_data=[{"object_type_id": "link", "rows": [{"id": "env"}]}])
again = oi.import_text(oi.export_manifest(with_rows, package_id="build", version="1.0.0", fmt="turtle"), "turtle", package_id="build").manifest
check(again["link_types"] == manifest["link_types"], "a reference row's IRI does not meet the link's", again["link_types"])

print(f"test_link_iri_collision: {passed} checks passed")
