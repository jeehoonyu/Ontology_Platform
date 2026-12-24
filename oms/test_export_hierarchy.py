"""A class hierarchy is kept, and the export states each property once (I52).

PLAN_MIDTERM_2026-12-24 P36. A manifest kept no hierarchy, only each type's full property list,
so the export wrote every inherited property again on every subclass: schema.org's 907 types
(842 properties of their own, 22,057 once inherited ones are counted) exported as 20 MB of
Turtle and could not be imported back. The importer now records each type's `parents`, and the
export writes rdfs:subClassOf and only what a class adds or changes; this platform's reader and
any RDFS reader inherit the rest. schema.org now exports as 2.9 MB and reads back to the same
manifest. A type that drops a parent's property, an unknown parent or a cycle is written in
full, as before.

  python oms/test_export_hierarchy.py
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402
from app.ontology_package_diff import diff_manifests  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix ex: <https://example.org/h#> .
ex:Thing a owl:Class ; owl:hasKey ( ex:code ) .
ex:code a owl:DatatypeProperty ; rdfs:domain ex:Thing ; rdfs:range xsd:string .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Thing ; rdfs:range xsd:string .
ex:start a owl:DatatypeProperty ; rdfs:domain ex:Thing ; rdfs:range xsd:date .
ex:end a owl:DatatypeProperty ; rdfs:domain ex:Thing ; rdfs:range xsd:date .
ex:ThingShape a sh:NodeShape ; sh:targetClass ex:Thing ;
  sh:property [ sh:path ex:code ; sh:minCount 1 ] , [ sh:path ex:end ; sh:lessThanOrEquals ex:start ] .
ex:Party a owl:Class ; rdfs:subClassOf ex:Thing .
ex:Person a owl:Class ; rdfs:subClassOf ex:Party .
ex:birthDate a owl:DatatypeProperty ; rdfs:domain ex:Person ; rdfs:range xsd:date .
ex:PersonShape a sh:NodeShape ; sh:targetClass ex:Person ; sh:property [ sh:path ex:name ; sh:minCount 1 ] .
"""
manifest = oi.import_text(MODEL, "turtle", package_id="h").manifest
types = {item["id"]: item for item in manifest["object_types"]}
check(types["Party"].get("parents") == ["Thing"] and types["Person"].get("parents") == ["Party"] and "parents" not in types["Thing"],
      "I52: the importer keeps each type's parents", {key: value.get("parents") for key, value in types.items()})
check(set(types["Person"]["properties"]) == {"code", "name", "start", "end", "birthDate"}, "and the full property list", types["Person"]["properties"])
check(not types["Party"]["properties"]["name"].get("required") and types["Person"]["properties"]["name"]["required"],
      "a subclass may tighten an inherited property", types["Person"]["properties"]["name"])

turtle = oi.export_manifest(manifest, package_id="h", version="1.0.0", fmt="turtle")
person = turtle[turtle.index("pkg:Person\n"):][:2500]
check("rdfs:subClassOf pkg:Party" in person and "pkg:Person-birthDate" in turtle and "pkg:Person-name" in turtle
      and "pkg:Person-code" not in turtle and "pkg:Party-code" not in turtle and "pkg:Party-start" not in turtle,
      "the export writes a property on the class that declares it or changes it, and the subclass names its parent", person)
check(turtle.count("owl:hasKey (pkg:Thing-code)") == 3, "an inherited key names the declaring class's property", person[:600])
for fmt in ("turtle", "jsonld", "rdfxml"):
    text = oi.export_manifest(manifest, package_id="h", version="1.0.0", fmt=fmt)
    check(oi.import_text(text, fmt, package_id="h").manifest == manifest, f"{fmt}: the export reads back to the same manifest")

standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
again = {item["id"]: item for item in oi.triples_to_manifest(standard, package_id="h").manifest["object_types"]}
check(set(again["Person"]["properties"]) == set(types["Person"]["properties"]) and again["Person"]["properties"]["code"]["required"]
      and again["Person"]["properties"]["end"].get("less_than_or_equals") == "start",
      "a reader of the standard triples alone inherits the properties, their rules and pair rules", again["Person"]["properties"])

# What cannot be written compactly is written in full, as before.
dropped = {**manifest, "object_types": [dict(item) for item in manifest["object_types"]]}
person_item = next(item for item in dropped["object_types"] if item["id"] == "Person")
person_item["properties"] = {key: value for key, value in person_item["properties"].items() if key != "start" and key != "end"}
text = oi.export_manifest(dropped, package_id="h", version="1.0.0", fmt="turtle")
check("pkg:Person-code" in text and "rdfs:subClassOf pkg:Party" not in text[text.index("pkg:Person\n"):][:2500]
      and oi.import_text(text, "turtle", package_id="h").manifest == dropped,
      "a type that drops a parent's property is written in full, with no parent")
for bad in (["Nowhere"], ["Person"]):
    broken = {**manifest, "object_types": [dict(item, parents=bad) if item["id"] == "Party" else item for item in manifest["object_types"]]}
    text = oi.export_manifest(broken, package_id="h", version="1.0.0", fmt="turtle")
    check(oi.import_text(text, "turtle", package_id="h").manifest == broken, f"an unknown parent or a cycle ({bad}) is written in full")

changed = {**manifest, "object_types": [dict(item, parents=[]) if item["id"] == "Person" else item for item in manifest["object_types"]]}
report = diff_manifests(manifest, changed)
check([(change["kind"], change["breaking"]) for change in report["changes"]] == [("parents_changed", False)],
      "the diff reports a change of parents, which breaks nothing", report["changes"])

# Review fixes: a type with no properties key, and a key inherited down a chain longer than
# the nesting limit, both survive the export.
bare = {**manifest, "object_types": manifest["object_types"] + [{"id": "Bare", "display_name": "Bare"}]}
check(oi.import_text(oi.export_manifest(bare, package_id="h", version="1.0.0", fmt="turtle"), "turtle", package_id="h").manifest == bare,
      "a type with no properties key reads back as it was")
chain = [{"id": "T0", "primary_key": "k", "properties": {"k": {"type": "string", "base_type": "string", "required": True}}}]
chain += [{"id": f"T{n}", "primary_key": "k", "parents": [f"T{n - 1}"], "properties": dict(chain[0]["properties"])} for n in range(1, 70)]
long_text = oi.export_manifest({"schema_version": 1, "object_types": chain, "link_types": [], "action_types": []},
                               package_id="h", version="1.0.0", fmt="turtle")
keys = set(re.findall(r"owl:hasKey \((pkg:[^)]+)\)", long_text))
check(keys == {"pkg:T0-k"} and "pkg:T0-k\n" in long_text, "a key inherited down 70 levels names the class that declares it", keys)

print(f"export hierarchy: {passed} checks passed")
