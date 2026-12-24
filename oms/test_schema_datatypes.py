"""schema.org's data types are read as datatypes, not as object types (I51).

PLAN_MIDTERM_2026-12-24 P35. schema.org declares Text, Number, Date and the rest as classes
(`schema:Text a rdfs:Class, schema:DataType`). Imported as published (schemaorg-current-https.ttl,
release 29.2), they became object types: Person had one property, `id`, and 3,403 links, 764 of
them to an object type "Text". They are now read as XSD datatypes, with their subclasses (such as
PronounceableText); a property whose rangeIncludes holds both a data type and a class keeps the
link and reports the plain value as dropped; and one whose rangeIncludes holds two data types
becomes text, which holds either. The release now gives 907 types, Thing has `name`, `url` and its
other plain properties, and Person's `birthDate` is a date.

  python oms/test_schema_datatypes.py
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


# Statements copied in shape from schema.org's own release file.
MODEL = """@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix schema: <https://schema.org/> .
schema:DataType a rdfs:Class ; rdfs:subClassOf rdfs:Class .
schema:Text a rdfs:Class, schema:DataType .
schema:Date a rdfs:Class, schema:DataType .
schema:Number a rdfs:Class, schema:DataType .
schema:Boolean a rdfs:Class, schema:DataType .
schema:URL a rdfs:Class ; rdfs:subClassOf schema:Text .
schema:PronounceableText a rdfs:Class ; rdfs:subClassOf schema:Text .
schema:CssSelectorType a rdfs:Class, schema:DataType .
schema:True a schema:Boolean .
schema:Thing a rdfs:Class .
schema:Person a rdfs:Class ; rdfs:subClassOf schema:Thing .
schema:Organization a rdfs:Class ; rdfs:subClassOf schema:Thing .
schema:name a rdf:Property ; schema:domainIncludes schema:Thing ; schema:rangeIncludes schema:Text .
schema:url a rdf:Property ; schema:domainIncludes schema:Thing ; schema:rangeIncludes schema:URL .
schema:birthDate a rdf:Property ; schema:domainIncludes schema:Person ; schema:rangeIncludes schema:Date .
schema:isFamilyFriendly a rdf:Property ; schema:domainIncludes schema:Thing ; schema:rangeIncludes schema:Boolean .
schema:phoneticText a rdf:Property ; schema:domainIncludes schema:Person ; schema:rangeIncludes schema:PronounceableText .
schema:cssSelector a rdf:Property ; schema:domainIncludes schema:Thing ; schema:rangeIncludes schema:CssSelectorType .
schema:height a rdf:Property ; schema:domainIncludes schema:Person ; schema:rangeIncludes schema:Number, schema:Text .
schema:worksFor a rdf:Property ; schema:domainIncludes schema:Person ; schema:rangeIncludes schema:Organization, schema:Text .
""".replace("rdf:Property", "<http://www.w3.org/1999/02/22-rdf-syntax-ns#Property>")
result = oi.import_text(MODEL, "turtle", package_id="schema")
types = {item["id"]: item["properties"] for item in result.manifest["object_types"]}
check(set(types) == {"Thing", "Person", "Organization"}, "I51: no data type becomes an object type", sorted(types))
person = types["Person"]
check(person["name"]["base_type"] == "string" and person["birthDate"]["base_type"] == "date"
      and person["isFamilyFriendly"]["base_type"] == "boolean", "a data type becomes the property's datatype, and a subclass inherits it", person)
check(person["url"]["base_type"] == "string" and person["phoneticText"]["base_type"] == "string"
      and person["cssSelector"]["base_type"] == "string", "a subclass of Text, and a data type schema.org added later, are text", person)
check(person["height"]["base_type"] == "string", "two data types in rangeIncludes become text, which holds either", person["height"])
links = {(link["id"], link["source_object_type_id"], link["target_object_type_id"]) for link in result.manifest["link_types"]}
check(links == {("worksFor", "Person", "Organization")} and "worksFor" not in person,
      "a class beside a data type keeps the link", links)
check(any(note["code"] == "DATA_RANGE_DROPPED" and note["subject"].endswith("worksFor") for note in result.report["notes"]),
      "and the plain value it drops is reported", result.report["notes"])
check(oi.import_text(MODEL.replace("https://schema.org/", "http://schema.org/"), "turtle", package_id="schema")
      .manifest["object_types"][1]["properties"]["birthDate"]["base_type"] == "date", "under the http namespace too")

print(f"schema datatypes: {passed} checks passed")
