"""A sub-property takes its super-property's domain and range (I46).

PLAN_MIDTERM_2026-12-24 P31. In RDFS a statement with a sub-property entails the same statement
with its super-property, so the super's rdfs:domain and rdfs:range hold for the sub-property too.
Large published ontologies (FIBO among them) declare a domain once and specialise it through
rdfs:subPropertyOf. The importer read only a property's own domain and range, so each such
sub-property was dropped with "no domain". It now takes the nearest super-property's, through
any number of steps, and a cycle of sub-properties ends rather than looping.

  python oms/test_sub_properties.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/f#> .
ex:Party a owl:Class . ex:Company a owl:Class .
ex:hasName a owl:DatatypeProperty ; rdfs:domain ex:Party ; rdfs:range xsd:string .
ex:hasLegalName rdfs:subPropertyOf ex:hasName .
ex:hasShortName a owl:DatatypeProperty ; rdfs:subPropertyOf ex:hasLegalName .
ex:hasFounded a owl:DatatypeProperty ; rdfs:subPropertyOf ex:hasName ; rdfs:range xsd:date .
ex:controls a owl:ObjectProperty ; rdfs:domain ex:Company ; rdfs:range ex:Company .
ex:owns rdfs:subPropertyOf ex:controls .
ex:loopA a owl:DatatypeProperty ; rdfs:subPropertyOf ex:loopB . ex:loopB rdfs:subPropertyOf ex:loopA .
"""
result = oi.import_text(MODEL, "turtle", package_id="fibo_like")
party = next(item for item in result.manifest["object_types"] if item["id"] == "Party")["properties"]
check({"hasLegalName", "hasShortName"} <= set(party), "I46: a sub-property, one or two steps down, lands on the super's domain", sorted(party))
check(party["hasLegalName"]["base_type"] == "string", "and takes its range", party["hasLegalName"])
check(party["hasFounded"]["base_type"] == "date", "a sub-property's own range wins over the super's", party["hasFounded"])
links = {link["id"]: link for link in result.manifest["link_types"]}
check(links.get("owns", {}).get("source_object_type_id") == "Company" and links["owns"]["target_object_type_id"] == "Company",
      "an object sub-property becomes a link between the super's classes", links.get("owns"))
check(any(note["code"] == "NO_DOMAIN" and note["subject"].endswith("loopA") for note in result.report["notes"]),
      "a cycle of sub-properties with no domain ends, reported as having none", result.report["notes"])

print(f"sub properties: {passed} checks passed")
