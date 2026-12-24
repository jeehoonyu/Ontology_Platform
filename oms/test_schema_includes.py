"""schema.org's domainIncludes and rangeIncludes are read (I48).

PLAN_MIDTERM_2026-12-24 P32. SOSA, the W3C and OGC sensor ontology, and schema.org itself give
their properties schema:domainIncludes and schema:rangeIncludes in place of rdfs:domain and
rdfs:range, so that a property does not force a class on its subjects. The importer read only the
RDFS terms: SOSA arrived with 15 classes, no link at all and two properties dropped. Where a
property states no rdfs:domain or rdfs:range, the schema.org terms are now read as a union, as
owl:unionOf is, under both schema.org namespaces, and each such property is reported.

  python oms/test_schema_includes.py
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


# Shaped after SOSA's own statements.
MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix schema: <http://schema.org/> .
@prefix s2: <https://schema.org/> .
@prefix ex: <https://example.org/sensors#> .
ex:Sensor a owl:Class . ex:Observation a owl:Class . ex:Actuation a owl:Class . ex:Procedure a owl:Class .
ex:madeObservation a owl:ObjectProperty ; schema:domainIncludes ex:Sensor ; schema:rangeIncludes ex:Observation .
ex:usedProcedure a owl:ObjectProperty ; schema:domainIncludes ex:Observation, ex:Actuation ; s2:rangeIncludes ex:Procedure .
ex:resultTime a owl:DatatypeProperty ; schema:domainIncludes ex:Observation, ex:Actuation ; rdfs:range xsd:dateTime .
ex:label a owl:DatatypeProperty ; rdfs:domain ex:Procedure ; schema:domainIncludes ex:Sensor ; rdfs:range xsd:string .
"""
result = oi.import_text(MODEL, "turtle", package_id="sensors")
types = {item["id"]: item["properties"] for item in result.manifest["object_types"]}
check("resultTime" in types["Observation"] and "resultTime" in types["Actuation"],
      "I48: a datatype property goes to each class schema:domainIncludes names", {key: sorted(value) for key, value in types.items()})
check(types["Observation"]["resultTime"]["base_type"] == "timestamp", "with its rdfs:range", types["Observation"]["resultTime"])
links = {(link["source_object_type_id"], link["target_object_type_id"]) for link in result.manifest["link_types"]}
check(("Sensor", "Observation") in links, "an object property becomes a link", links)
check({("Observation", "Procedure"), ("Actuation", "Procedure")} <= links, "for each class named, under https://schema.org/ too", links)
check("label" in types["Procedure"] and "label" not in types["Sensor"], "rdfs:domain, where stated, wins over domainIncludes", types["Sensor"])
codes = [note["code"] for note in result.report["notes"]]
check(codes.count("INCLUDES_READ") == 3 and "NO_DOMAIN" not in codes and "NO_ENDPOINTS" not in codes,
      "each property read that way is reported, and none is dropped", codes)

print(f"schema includes: {passed} checks passed")
