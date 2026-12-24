"""Individuals with several values of a one-value property install (I58).

PLAN_MIDTERM_2026-12-24 P42, found by installing FIBO FND and BE with their individuals. FIBO
gives two currencies two ISO numeric codes and three compass points two tags, on properties
that hold one value. The import carried the list, validation passed, and the install was
refused with "expected string, got list", so none of FIBO's 1,149 reference rows installed. The
import now keeps the first value in order and reports the rest (SEVERAL_VALUES), and
validation runs install's own checks on every reference row, naming the row, so such a version
is stopped before it is published (see test_package_reference_data.py).

  python oms/test_reference_several_values.py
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
@prefix ex: <https://example.org/fx#> .
ex:Currency a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:numericCode ; owl:minCardinality 1 ] .
ex:numericCode a owl:DatatypeProperty ; rdfs:domain ex:Currency ; rdfs:range xsd:string .
ex:Leone a ex:Currency ; ex:numericCode "925", "694" .
ex:Euro a ex:Currency ; ex:numericCode "978" .
"""
result = oi.import_text(MODEL, "turtle", package_id="fx", individuals=True)
rows = {row["id"]: row for row in result.manifest["reference_data"][0]["rows"]}
check(rows["Leone"]["numericCode"] == "694" and rows["Euro"]["numericCode"] == "978",
      "I58: a one-value property keeps the first value in order", rows)
notes = [note for note in result.report["notes"] if note["code"] == "SEVERAL_VALUES"]
check(len(notes) == 1 and "Leone" in notes[0]["message"] and "numericCode" in notes[0]["message"], "and the rest is reported", notes)
check(oi.import_text(MODEL, "turtle", package_id="fx", individuals=True).manifest == result.manifest, "the same on every read")

print(f"reference several values: {passed} checks passed")
