"""A class's own `id` property no longer leaves it without a key (I62).

PLAN_MIDTERM_2026-12-24 P45, found by importing QUDT (`SCHEMA_QUDT.ttl`): its `qudt:id` falls
on 52 classes, and since `id` was taken the importer gave them no key, so they could carry no
reference data and the report asked for a key by hand. The records reader meanwhile named
those values `id_2`, a property the model did not have, so they never loaded. The class's own
`id` that is not its key is now `id_2` in the model as well, `id` is the key the local name
fills, and the rename is reported. A declared key named `id` is kept as it is.

  python oms/test_ontology_own_id.py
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
@prefix q: <https://example.org/qudt#> .
q:Concept a owl:Class .
q:Unit a owl:Class ; rdfs:subClassOf q:Concept .
q:id a owl:DatatypeProperty ; rdfs:domain q:Concept ; rdfs:range xsd:string .
q:symbol a owl:DatatypeProperty ; rdfs:domain q:Unit ; rdfs:range xsd:string .
q:Keyed a owl:Class ; owl:hasKey ( q:keyedId ) .
q:keyedId a owl:DatatypeProperty ; rdfs:domain q:Keyed ; rdfs:range xsd:string ; rdfs:label "id" .
q:M a q:Unit ; q:id "U-001" ; q:symbol "m" .
"""
result = oi.import_text(MODEL, "turtle", package_id="qudt", individuals=True)
types = {item["id"]: item for item in result.manifest["object_types"]}
check(types["Concept"]["primary_key"] == "id" and types["Unit"]["primary_key"] == "id"
      and set(types["Unit"]["properties"]) == {"id", "id_2", "symbol"}, "I62: the class gets the key, its own id renamed", types["Unit"])
check(sum(1 for note in result.report["notes"] if note["code"] == "PROPERTY_RENAMED") == 2
      and not any(note["code"] == "NO_PRIMARY_KEY" for note in result.report["notes"]), "the rename is reported", result.report["notes"])
check(types["Keyed"]["primary_key"] == "keyedId", "a declared key is kept", types["Keyed"])
rows = result.manifest["reference_data"][0]["rows"]
check(rows == [{"id": "M", "id_2": "U-001", "symbol": "m"}], "the ontology's id values carry, next to the local name", rows)
records = oi.triples_to_records(oi.parse_turtle(MODEL))["records"]["Unit"][0]
check(records["id"] == "M" and records["id_2"] == "U-001", "under the name the records reader gives them", records)

print(f"ontology own id: {passed} checks passed")
