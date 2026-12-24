"""OWL 2 datatype restrictions and enumerations become property rules (I35).

PLAN_MIDTERM_2026-12-24 P19. Protégé writes "a quantity above zero" as the range
`xsd:integer[> 0]`: an owl:onDatatype with owl:withRestrictions, each restriction one XML
Schema facet. It writes "BUY or SELL" as owl:oneOf on a data range, and may name such a range
as a datatype of its own. The importer read only a range that was an XSD datatype's IRI, so each
of these arrived as a text property with no rules, and nothing said so. Each facet with a form
here (inclusive and exclusive bounds, lengths, pattern) and each enumeration is now carried, a
named datatype is followed to its definition, and a facet with no form is reported.

  python oms/test_owl_datatype_ranges.py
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
@prefix ex: <https://example.org/trading#> .
ex:Trade a owl:Class .
ex:side a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range [ a rdfs:Datatype ; owl:oneOf ( "BUY" "SELL" ) ] .
ex:lots a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range [ a rdfs:Datatype ; owl:oneOf ( 1 10 100 ) ] .
ex:quantity a owl:DatatypeProperty ; rdfs:domain ex:Trade ;
  rdfs:range [ a rdfs:Datatype ; owl:onDatatype xsd:integer ; owl:withRestrictions ( [ xsd:minExclusive 0 ] [ xsd:maxInclusive 1000000 ] ) ] .
ex:currency a owl:DatatypeProperty ; rdfs:domain ex:Trade ;
  rdfs:range [ a rdfs:Datatype ; owl:onDatatype xsd:string ; owl:withRestrictions ( [ xsd:pattern "^[A-Z]{3}$" ] [ xsd:length 3 ] ) ] .
ex:Percent a rdfs:Datatype ; owl:equivalentClass [ a rdfs:Datatype ; owl:onDatatype xsd:decimal ;
  owl:withRestrictions ( [ xsd:minInclusive 0 ] [ xsd:maxInclusive 100 ] [ xsd:totalDigits 5 ] ) ] .
ex:fee a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range ex:Percent .
ex:Venue a rdfs:Datatype ; owl:equivalentClass [ a rdfs:Datatype ; owl:unionOf ( xsd:string xsd:integer ) ] .
ex:venue a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range ex:Venue .
ex:note rdfs:domain ex:Trade ; rdfs:range [ a rdfs:Datatype ; owl:onDatatype xsd:string ; owl:withRestrictions ( [ xsd:maxLength 280 ] ) ] .
"""

result = oi.import_text(MODEL, "turtle", package_id="trading")
properties = result.manifest["object_types"][0]["properties"]
notes = result.report["notes"]
check(properties["side"]["base_type"] == "string" and properties["side"]["enum"] == ["BUY", "SELL"],
      "I35: an enumeration of text is an enum", properties["side"])
check(properties["lots"]["base_type"] == "integer" and properties["lots"]["enum"] == [1, 10, 100],
      "an enumeration of numbers keeps their type", properties["lots"])
check(properties["quantity"]["base_type"] == "integer" and properties["quantity"]["exclusive_minimum"] == 0
      and properties["quantity"]["maximum"] == 1000000 and "minimum" not in properties["quantity"],
      "xsd:integer[> 0, <= 1000000] is an integer with a strict lower and an inclusive upper bound", properties["quantity"])
check(properties["currency"]["pattern"] == "^[A-Z]{3}$" and properties["currency"]["min_length"] == 3
      and properties["currency"]["max_length"] == 3, "a pattern and xsd:length are carried", properties["currency"])
check(properties["fee"]["base_type"] == "decimal" and properties["fee"]["minimum"] == 0 and properties["fee"]["maximum"] == 100,
      "a named datatype is followed to its definition", properties["fee"])
check(any(note["code"] == "CONSTRAINT_NOT_CARRIED" and "totalDigits" in note["message"] for note in notes),
      "a facet with no form here is reported", notes)
check(properties["venue"]["base_type"] == "string" and any("unionOf" in note["message"] for note in notes),
      "a union of datatypes is read as text and reported", notes)
check(properties["note"].get("max_length") == 280,
      "a property with no OWL declaration whose range is a data range is still read as data", properties.get("note"))
check(not any(note["code"] in ("INDIVIDUALS_SKIPPED", "UNKNOWN_DATATYPE") and "Percent" in note["message"] for note in notes)
      and not any(note["code"] == "INDIVIDUALS_SKIPPED" for note in notes),
      "a named datatype is not taken for an individual", notes)

# The rules are the platform's own, so the SHACL export states them and they read back.
turtle = oi.export_manifest(result.manifest, package_id="trading", version="1.0.0", fmt="turtle")
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
again = oi.triples_to_manifest(standard, package_id="trading").manifest["object_types"][0]["properties"]
check(all(again[name].get(key) == properties[name].get(key) for name in ("side", "lots", "quantity", "currency", "fee")
          for key in ("enum", "minimum", "maximum", "exclusive_minimum", "pattern", "min_length", "max_length")),
      "and survive the platform's own export and a standard reader", {name: again[name] for name in ("quantity", "fee")})

# I39: the export states the same rules as OWL data ranges, so a reader of OWL alone, with every
# SHACL and platform triple removed, still gets them.
owl_only = [triple for triple in oi.parse_turtle(turtle)
            if not triple[1].value.startswith((oi.OP, oi.SH))
            and not (isinstance(triple[2], oi.IRI) and triple[2].value.startswith(oi.SH))]
owl_read = oi.triples_to_manifest(owl_only, package_id="trading").manifest["object_types"][0]["properties"]
check(all(owl_read[name].get(key) == properties[name].get(key) for name in ("side", "lots", "quantity", "currency", "fee")
          for key in ("enum", "minimum", "maximum", "exclusive_minimum", "pattern", "min_length", "max_length")),
      "I39: the OWL triples alone carry the rules", {name: owl_read[name] for name in ("quantity", "currency")})
check("owl:withRestrictions" in turtle and "owl:oneOf" in turtle, "as owl:withRestrictions and owl:oneOf")

print(f"owl datatype ranges: {passed} checks passed")
