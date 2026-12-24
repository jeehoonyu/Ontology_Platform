"""The JSON-LD export uses an inline context, and says what the Turtle export says (I43).

PLAN_MIDTERM_2026-12-24 P27. The JSON-LD export wrote every IRI in full with two-space
indentation, four times the size of the same model in Turtle, so a model of a few hundred classes
exported as JSON-LD went past the 5 MB that every import accepts. It now writes an inline
@context of the standard prefixes and compact IRIs, which any JSON-LD processor expands back.

  python oms/test_jsonld_export.py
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


def model(size):
    lines = ["@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .", "@prefix owl: <http://www.w3.org/2002/07/owl#> .",
             "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .", "@prefix ex: <https://example.org/big#> ."]
    for i in range(size):
        parent = f" ; rdfs:subClassOf ex:C{i // 2}" if i else ""
        lines.append(f'ex:C{i} a owl:Class ; rdfs:label "Class {i}"{parent} .')
        lines.append(f"ex:p{i} a owl:DatatypeProperty ; rdfs:domain ex:C{i} ; rdfs:range xsd:string .")
        lines.append(f"ex:l{i} a owl:ObjectProperty ; rdfs:domain ex:C{i} ; rdfs:range ex:C{(i * 7) % size} .")
    return "\n".join(lines)


manifest = oi.triples_to_manifest(oi.parse_turtle(model(200)), package_id="big").manifest
manifest["object_types"][0]["properties"]["note"] = {"type": "string", "base_type": "string", "description": "Täglich \"quoted\""}
jsonld = oi.export_manifest(manifest, package_id="big", version="1.0.0", fmt="jsonld")
turtle = oi.export_manifest(manifest, package_id="big", version="1.0.0", fmt="turtle")
document = json.loads(jsonld)
check(document["@context"]["owl"] == oi.OWL and document["@context"]["pkg"] == oi.package_base("big", "1.0.0"),
      "I43: the export carries an inline context of the standard prefixes", document["@context"])
check('"owl:Class"' in jsonld and oi.OWL + "Class" not in jsonld, "and writes IRIs compactly")


def shape(triples):
    hide = lambda term: "_:b" if isinstance(term, oi.BNode) else repr(term)  # noqa: E731
    return sorted((hide(s), hide(p), hide(o)) for s, p, o in triples)


check(shape(oi.parse_jsonld(jsonld)) == shape(oi.parse_turtle(turtle)), "it says exactly what the Turtle export says")
check(oi.import_text(jsonld, "jsonld", package_id="big").manifest == oi.import_text(turtle, "turtle", package_id="big").manifest,
      "and reads back to the same package")
check(len(jsonld) < 2.5 * len(turtle), "at under two and a half times the Turtle's size", (len(jsonld), len(turtle)))

print(f"jsonld export: {passed} checks passed")
