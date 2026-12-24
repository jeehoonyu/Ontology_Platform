"""owl:deprecated crosses the import and the export (I45).

PLAN_MIDTERM_2026-12-24 P30. OWL 2 marks a term kept only for old data with owl:deprecated. A
deprecated property arrived as an active one, so its rules were enforced on new writes, and an
archived property was written as an ordinary one to any reader not looking at its SHACL shape. A
deprecated property is now archived (kept, not enforced), the export marks an archived one
owl:deprecated, and a deprecated class, which has no such status here, is reported.

  python oms/test_owl_deprecated.py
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
@prefix ex: <https://example.org/m#> .
ex:Trade a owl:Class .
ex:OldTrade a owl:Class ; owl:deprecated true .
ex:ticket a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:string ; owl:deprecated true .
ex:legacyRef a owl:DeprecatedProperty, owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:string .
ex:price a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:decimal .
"""
result = oi.import_text(MODEL, "turtle", package_id="m")
trade = next(item for item in result.manifest["object_types"] if item["id"] == "Trade")["properties"]
check(trade["ticket"].get("status") == "archived" and trade["legacyRef"].get("status") == "archived",
      "I45: a deprecated property arrives archived, kept for old data and enforced on nothing", trade)
check(trade["price"].get("status") in (None, "active"), "an ordinary one stays active", trade["price"])
check(any(note["code"] == "DEPRECATED_CLASS" and note["subject"].endswith("OldTrade") for note in result.report["notes"]),
      "a deprecated class is reported", result.report["notes"])
turtle = oi.export_manifest(result.manifest, package_id="m", version="1.0.0", fmt="turtle")
ticket = turtle[turtle.index("pkg:Trade-ticket\n"):][:400]
check("owl:deprecated true" in ticket, "the export marks an archived property owl:deprecated", ticket)
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith((oi.OP, oi.SH))
            and not (isinstance(triple[2], oi.IRI) and triple[2].value.startswith(oi.SH))]
again = next(item for item in oi.triples_to_manifest(standard, package_id="m").manifest["object_types"] if item["id"] == "Trade")
check(again["properties"]["ticket"].get("status") == "archived", "and a reader of OWL alone gets it back", again["properties"]["ticket"])

# Review fix: the plain-text form many ontologies write counts too.
plain = oi.import_text(MODEL.replace("owl:deprecated true", 'owl:deprecated "true"'), "turtle", package_id="m").manifest
check(next(item for item in plain["object_types"] if item["id"] == "Trade")["properties"]["ticket"].get("status") == "archived",
      'owl:deprecated "true" as plain text is read')

print(f"owl deprecated: {passed} checks passed")
