"""Nested objects without identifiers become records (I54).

PLAN_MIDTERM_2026-12-24 P38. Structured data nests objects with no @id: a Product's `offers`
is an Offer, and the Offer's `seller` an Organization. The records reader dropped every blank
node, so of a product page only the product arrived. A typed blank node is now a record named
after where it sits (`<parent>.<property>`, numbered when a property holds several), the same
on every read so a reload updates it, and the parent's value names it, so a link in the model
connects the two. A blank node typed only with the model's own vocabulary (an OWL restriction,
an RDF list) is not data and stays out.

  python oms/test_nested_records.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


PAGE = {"@context": "https://schema.org", "@type": "Product", "@id": "https://shop.example/p/42", "name": "Kettle",
        "brand": {"@type": "Brand", "name": "Acme"},
        "offers": [{"@type": "Offer", "price": "29.99", "seller": {"@type": "Organization", "name": "Shop"}},
                   {"@type": "Offer", "price": "31"}],
        "review": {"reviewBody": "untyped, so not a record"}}
result = oi.triples_to_records(oi.parse_jsonld(json.dumps(PAGE)), id_prefix="web:")
records = result["records"]
check(records["Product"][0]["brand"] == "web:42.brand" and records["Product"][0]["offers"] == ["web:42.offers.1", "web:42.offers.2"],
      "I54: the parent's value names each nested record", records["Product"])
check(records["Brand"][0]["name"] == "Acme" and [row["price"] for row in records["Offer"]] == ["29.99", "31"]
      and records["Organization"][0]["id"] == "web:42.offers.1.seller",
      "each typed nested object is a record, nested ones too", records)
check(oi.triples_to_records(oi.parse_jsonld(json.dumps(PAGE)), id_prefix="web:")["records"] == records,
      "the names are the same on every read, so a reload updates the same records")
check("Review" not in records and any(note["code"] == "BLANK_NODE_VALUES" for note in result["notes"]),
      "an untyped nested object is still left out, and reported", result["notes"])

# With a model in the same file, the nested record is linked, and the model's own blank nodes stay out.
MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/shop#> .
ex:Product a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:name ; owl:cardinality 1 ] .
ex:Offer a owl:Class .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Product ; rdfs:range xsd:string .
ex:price a owl:DatatypeProperty ; rdfs:domain ex:Offer ; rdfs:range xsd:decimal .
ex:offers a owl:ObjectProperty ; rdfs:domain ex:Product ; rdfs:range ex:Offer .
ex:kettle a ex:Product ; ex:name "Kettle" ; ex:offers [ a ex:Offer ; ex:price 29.99 ] .
"""
linked = oi.triples_to_records(oi.parse_turtle(MODEL))
check(set(linked["records"]) == {"Product", "Offer"}, "a restriction is not a record", sorted(linked["records"]))
check(linked["links"] == {"offers": [{"source_id": "kettle", "target_id": "kettle.offers"}]}
      and linked["records"]["Offer"][0]["price"] == 29.99, "a link in the model connects parent and nested record", linked["links"])

# Review fixes: nested objects under two parents of the same local name stay apart, and the
# items of a list are named by their position under the property that holds the list.
TWO = """@prefix s: <http://schema.org/> .
<https://a.example/item#p1> a s:Product ; s:offers [ a s:Offer ; s:price "10" ] .
<https://b.example/item#p1> a s:Product ; s:offers [ a s:Offer ; s:price "99" ] .
"""
offers = oi.triples_to_records(oi.parse_turtle(TWO))["records"]["Offer"]
check(sorted(row["price"] for row in offers) == ["10", "99"], "two parents of the same local name keep their own nested records", offers)
LIST = {"@context": "https://schema.org", "@id": "https://ex.org/L", "type": "ItemList",
        "itemListElement": {"@list": [{"type": "ListItem", "position": 1}, {"type": "ListItem", "position": 2}]}}
items = oi.triples_to_records(oi.parse_jsonld(json.dumps(LIST)))["records"]
check([row["id"] for row in items["ListItem"]] == ["L.itemListElement.1", "L.itemListElement.2"],
      "list items are named by position, and schema.org's `type` alias is read as @type", items)

print(f"nested records: {passed} checks passed")
