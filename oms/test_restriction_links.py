"""A restriction on a subclass gives it its own link (I55).

PLAN_MIDTERM_2026-12-24 P39, found in FIBO. FIBO states a property once and narrows it on each
class with a restriction: every Ownership has an owning party, and every BeneficialOwnership a
beneficial owner. A link here joins two exact types, but the importer kept one link per
property, so each later restriction only adjusted the first link's cardinality: 294 of FIBO's
restrictions were folded into another class's link, and a BeneficialOwnership object had no link
to hold its owner. Each (property, class, filler) now gets a link of its own, named
`<property>_<class>_<filler>`, unless it is the same class narrowing the property's range, which
stays one link. FIBO FND and BE go from 240 links to 533.

  python oms/test_restriction_links.py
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
@prefix ex: <https://example.org/own#> .
ex:Party a owl:Class . ex:Owner a owl:Class ; rdfs:subClassOf ex:Party .
ex:BeneficialOwner a owl:Class ; rdfs:subClassOf ex:Owner .
ex:Asset a owl:Class .
ex:Ownership a owl:Class ;
  rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:hasOwningParty ; owl:someValuesFrom ex:Owner ] ,
                  [ a owl:Restriction ; owl:onProperty ex:hasOwnedAsset ; owl:allValuesFrom ex:Asset ] .
ex:BeneficialOwnership a owl:Class ; rdfs:subClassOf ex:Ownership ,
  [ a owl:Restriction ; owl:onProperty ex:hasOwningParty ; owl:onClass ex:BeneficialOwner ; owl:qualifiedCardinality 1 ] .
ex:hasOwningParty a owl:ObjectProperty ; rdfs:domain ex:Ownership ; rdfs:range ex:Party .
ex:hasOwnedAsset a owl:ObjectProperty .
ex:ownership1 a ex:BeneficialOwnership ; ex:hasOwningParty ex:jane .
ex:jane a ex:BeneficialOwner .
"""
result = oi.import_text(MODEL, "turtle", package_id="own")
links = {(link["id"], link["source_object_type_id"], link["target_object_type_id"], link["cardinality"])
         for link in result.manifest["link_types"]}
check(("hasOwningParty", "Ownership", "Party", "MANY_TO_MANY") in links,
      "the property's own domain and range keep the plain link, a narrower filler on the same class folded in", links)
check(("hasOwningParty_BeneficialOwnership_BeneficialOwner", "BeneficialOwnership", "BeneficialOwner", "MANY_TO_ONE") in links,
      "I55: a subclass's restriction is its own link, with its cardinality", links)
check(("hasOwnedAsset", "Ownership", "Asset", "MANY_TO_MANY") in links and len(links) == 3, "and nothing else is added", links)
records = oi.triples_to_records(oi.parse_turtle(MODEL))
check(records["links"] == {"hasOwningParty_BeneficialOwnership_BeneficialOwner": [{"source_id": "ownership1", "target_id": "jane"}]},
      "data between the subclasses lands on the subclass's link", records["links"])
for fmt in ("turtle", "jsonld", "rdfxml"):
    text = oi.export_manifest(result.manifest, package_id="own", version="1.0.0", fmt=fmt)
    check(oi.import_text(text, fmt, package_id="own").manifest == result.manifest, f"{fmt}: the links read back")

print(f"restriction links: {passed} checks passed")
