"""OWL 2 keys: owl:hasKey is read as the type's primary key and written with it (I36).

PLAN_MIDTERM_2026-12-24 P20. OWL 2 states which property identifies an individual with
owl:hasKey. The importer did not read it, so a class keyed by a trade id arrived keyed by an
added `id` (the IRI's local name), and the export stated its key only in this platform's own
op:primaryKey. A one-property key is now the primary key, a subclass takes its superclass's,
a compound key (which a type here cannot have) is reported, and the export writes owl:hasKey.

  python oms/test_owl_keys.py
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
@prefix ex: <https://example.org/keys#> .
ex:Trade a owl:Class ; owl:hasKey ( ex:tradeId ) .
ex:Fill a owl:Class ; rdfs:subClassOf ex:Trade .
ex:Leg a owl:Class ; owl:hasKey ( ex:tradeRef ex:legNo ) .
ex:Desk a owl:Class ; owl:hasKey ( ex:nowhere ) .
ex:tradeId a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:string .
ex:tradeRef a owl:DatatypeProperty ; rdfs:domain ex:Leg ; rdfs:range xsd:string .
ex:legNo a owl:DatatypeProperty ; rdfs:domain ex:Leg ; rdfs:range xsd:integer .
ex:t1 a ex:Trade ; ex:tradeId "T-001" .
"""

result = oi.import_text(MODEL, "turtle", package_id="keys", individuals=True)
keys = {item["id"]: item["primary_key"] for item in result.manifest["object_types"]}
notes = result.report["notes"]
check(keys["Trade"] == "tradeId", "I36: a one-property owl:hasKey is the primary key", keys)
check(keys["Fill"] == "tradeId", "a subclass takes its superclass's key", keys)
check(keys["Leg"] == "id" and any(note["code"] == "COMPOUND_KEY" and note["subject"].endswith("Leg") for note in notes),
      "a compound key is reported, and the type falls back to the added id", notes)
check(keys["Desk"] == "id" and any(note["code"] == "PRIMARY_KEY_UNDECLARED" and note["subject"].endswith("Desk") for note in notes),
      "a key naming a property the class lacks is reported", notes)
trade_rows = next(block["rows"] for block in result.manifest["reference_data"] if block["object_type_id"] == "Trade")
check(trade_rows == [{"tradeId": "T-001"}], "an individual's row is keyed by the declared key", trade_rows)

turtle = oi.export_manifest(result.manifest, package_id="keys", version="1.0.0", fmt="turtle")
check("owl:hasKey (pkg:Trade-tradeId)" in turtle, "the export writes the key as owl:hasKey", turtle[:400])
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
again = {item["id"]: item["primary_key"] for item in oi.triples_to_manifest(standard, package_id="keys").manifest["object_types"]}
check(again["Trade"] == "tradeId" and again["Leg"] == "id", "and a reader of the standard triples alone gets every key back", again)

print(f"owl keys: {passed} checks passed")
