"""An OWL import says what it did not carry, and reads descriptions where ontologies keep them (I37).

PLAN_MIDTERM_2026-12-24 P21. An import of a typical published model dropped several facts
without a word: two classes declared equivalent became two unrelated types; a property's
transitivity or symmetry vanished (uniqueness too, until I38 gave it a form); and a transitive
or symmetric property was counted as a "typed individual", so the report said data had been
skipped when none had. Descriptions written as skos:definition or Dublin Core's description,
which many published ontologies use in place of rdfs:comment, were left out.

  python oms/test_import_reports.py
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
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix dcterms: <http://purl.org/dc/terms/> .
@prefix ex: <https://example.org/market#> .
ex:Party a owl:Class ; skos:definition "Someone who trades"@en .
ex:Company a owl:Class ; rdfs:subClassOf ex:Party ; dcterms:description "A registered business" .
ex:Firm a owl:Class ; owl:equivalentClass ex:Company .
ex:Person a owl:Class ; rdfs:subClassOf ex:Party ; rdfs:comment "A natural person" ; skos:definition "Not used" .
ex:lei a owl:DatatypeProperty, owl:InverseFunctionalProperty ; rdfs:domain ex:Company ; rdfs:range xsd:string ;
  skos:definition "Legal Entity Identifier" .
ex:parent a owl:ObjectProperty, owl:TransitiveProperty ; rdfs:domain ex:Company ; rdfs:range ex:Company .
ex:knows a owl:ObjectProperty, owl:SymmetricProperty ; rdfs:domain ex:Person ; rdfs:range ex:Person .
"""

result = oi.import_text(MODEL, "turtle", package_id="market")
types = {item["id"]: item for item in result.manifest["object_types"]}
notes = result.report["notes"]
codes = [note["code"] for note in notes]
check(types["Party"]["description"] == "Someone who trades" and types["Company"]["description"] == "A registered business",
      "I37: skos:definition and dcterms:description are read as descriptions", {k: v["description"] for k, v in types.items()})
check(types["Person"]["description"] == "A natural person", "rdfs:comment still comes first")
check(types["Company"]["properties"]["lei"].get("description") == "Legal Entity Identifier", "for properties too")
check(any(note["code"] == "EQUIVALENT_CLASSES" and note["subject"].endswith("Firm") for note in notes),
      "two equivalent classes imported as two types are reported", notes)
characteristics = " ".join(note["message"] for note in notes if note["code"] == "CHARACTERISTIC_NOT_CARRIED")
check("transitivity" in characteristics and "symmetry" in characteristics,
      "transitivity and symmetry are reported", characteristics)
check(types["Company"]["properties"]["lei"].get("unique") is True and "InverseFunctional" not in characteristics,
      "uniqueness is carried, since I38 gave it a form", types["Company"]["properties"]["lei"])
check("INDIVIDUALS_SKIPPED" not in codes, "a transitive or symmetric property is not counted as data skipped", codes)
check({link["id"] for link in result.manifest["link_types"]} == {"parent", "knows"}, "the properties themselves still import")

# I47: a term named with skos:prefLabel, as many published ontologies do, keeps that name.
named = oi.import_text("""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <https://example.org/n#> .
ex:LegalEntity a owl:Class ; skos:prefLabel "legal entity"@en .
ex:lei a owl:DatatypeProperty ; rdfs:domain ex:LegalEntity ; rdfs:range xsd:string ; skos:prefLabel "LEI"@en .
""", "turtle", package_id="named").manifest["object_types"][0]
check(named["display_name"] == "legal entity" and named["properties"]["lei"].get("display_name") == "LEI",
      "I47: skos:prefLabel names a class and a property when rdfs:label is absent", named)

print(f"import reports: {passed} checks passed")
