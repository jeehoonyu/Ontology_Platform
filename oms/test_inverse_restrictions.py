"""Restrictions on an inverse property, and honest "no ends" notes (I56).

PLAN_MIDTERM_2026-12-24 P40, found in W3C SSN. SSN says "every Input is the input of some
Procedure" as `ssn:Input ⊑ ∀ inverse(ssn:hasInput).sosa:Procedure`. Such a restriction was
reported as having no property, and so was the link it implies. It now gives the link from the
filler to the class (Procedure to Input under hasInput), with no count, since how many there are
has no form on the filler. And a property that OWL leaves without domain or range but a shape
or restriction gives ends is no longer reported as having none: FIBO FND and BE drop 65 such
notes, each for a link that was in fact made.

  python oms/test_inverse_restrictions.py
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
@prefix ex: <https://example.org/ssn#> .
ex:Procedure a owl:Class . ex:Input a owl:Class . ex:Output a owl:Class . ex:Stimulus a owl:Class .
ex:hasInput a owl:ObjectProperty .
ex:hasOutput a owl:ObjectProperty .
ex:isProxyFor a owl:ObjectProperty .
ex:Input rdfs:subClassOf [ a owl:Restriction ; owl:onProperty [ owl:inverseOf ex:hasInput ] ; owl:allValuesFrom ex:Procedure ] ,
                         [ a owl:Restriction ; owl:onProperty [ owl:inverseOf ex:hasInput ] ; owl:minCardinality 1 ] .
ex:Procedure rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:hasOutput ; owl:allValuesFrom ex:Output ] .
ex:Output rdfs:subClassOf [ a owl:Restriction ; owl:onProperty [ owl:inverseOf ex:hasOutput ] ; owl:someValuesFrom ex:Procedure ] .
"""
result = oi.import_text(MODEL, "turtle", package_id="ssn")
links = {(link["id"], link["source_object_type_id"], link["target_object_type_id"], link["cardinality"])
         for link in result.manifest["link_types"]}
check(("hasInput", "Procedure", "Input", "MANY_TO_MANY") in links, "I56: an inverse restriction gives the link from the filler", links)
check([link for link in links if link[0].startswith("hasOutput")] == [("hasOutput", "Procedure", "Output", "MANY_TO_MANY")],
      "the same link stated both ways is one link", links)
codes = [(note["code"], note["subject"].rsplit("#", 1)[-1]) for note in result.report["notes"]
         if note["code"] in ("NO_ENDPOINTS", "RESTRICTION_NOT_CARRIED")]
check(("NO_ENDPOINTS", "hasInput") not in codes and ("NO_ENDPOINTS", "hasOutput") not in codes,
      "a property whose ends came from a restriction is not reported as having none", codes)
check(("NO_ENDPOINTS", "isProxyFor") in codes and codes.count(("RESTRICTION_NOT_CARRIED", "Input")) == 1,
      "one with no ends at all still is, and so is an inverse restriction that names no class", codes)

print(f"inverse restrictions: {passed} checks passed")
