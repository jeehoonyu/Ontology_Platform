"""OWL restrictions say what is required, as SHACL shapes do (I29).

PLAN_MIDTERM_2026-12-24 P14. Protégé, and most OWL written by hand, states "every equity has
exactly one ISIN" with an `owl:Restriction` on the class, not with SHACL. The importer read
only SHACL, so such a model arrived with nothing required and every link many-to-many. Each
class's restrictions on a property are now read as the SHACL property shape they correspond to.

  python oms/test_owl_restrictions.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'owl_restrictions.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


PREFIXES = """@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/m#> .
"""
TURTLE = PREFIXES + """
ex:Security a owl:Class ;
  rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:isin ; owl:cardinality "1"^^xsd:nonNegativeInteger ] .
ex:Equity a owl:Class ; rdfs:subClassOf ex:Security ;
  rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:ticker ; owl:someValuesFrom xsd:string ] ,
                  [ a owl:Restriction ; owl:onProperty ex:issuedBy ; owl:maxCardinality 1 ] ,
                  [ a owl:Restriction ; owl:onProperty ex:issuedBy ; owl:allValuesFrom ex:Issuer ] ,
                  [ a owl:Restriction ; owl:onProperty ex:listedOn ; owl:minQualifiedCardinality 1 ; owl:onClass ex:Exchange ] ,
                  [ a owl:Restriction ; owl:onProperty ex:note ; owl:minCardinality 0 ] ,
                  [ a owl:Restriction ; owl:onProperty ex:kind ; owl:hasValue "common" ] .
ex:Issuer a owl:Class .
ex:Exchange a owl:Class .
ex:isin a owl:DatatypeProperty ; rdfs:range xsd:string .
ex:note a owl:DatatypeProperty ; rdfs:domain ex:Equity ; rdfs:range xsd:string .
ex:issuedBy a owl:ObjectProperty .
ex:listedOn a owl:ObjectProperty .
"""

result = oi.import_text(TURTLE, "turtle", package_id="m")
types = {item["id"]: item for item in result.manifest["object_types"]}
links = {item["id"]: item for item in result.manifest["link_types"]}
codes = [note["code"] for note in result.report["notes"]]
check(types["Security"]["properties"]["isin"]["required"] is True, "I29: owl:cardinality 1 makes a property required")
check(types["Equity"]["properties"]["isin"]["required"] is True, "and a subclass inherits it")
check(types["Equity"]["properties"]["ticker"] == {**types["Equity"]["properties"]["ticker"], "required": True, "base_type": "string"},
      "owl:someValuesFrom a datatype declares a required property of that type", types["Equity"]["properties"]["ticker"])
check(types["Equity"]["properties"]["note"]["required"] is False, "owl:minCardinality 0 requires nothing")
check("issuedBy" not in types["Equity"]["properties"] and links["issuedBy"]["source_object_type_id"] == "Equity"
      and links["issuedBy"]["target_object_type_id"] == "Issuer" and links["issuedBy"]["cardinality"] == "MANY_TO_ONE",
      "a class's two restrictions on one property combine: owl:allValuesFrom names the end, owl:maxCardinality 1 makes it many-to-one",
      links.get("issuedBy"))
check(links["listedOn"]["target_object_type_id"] == "Exchange" and links["listedOn"]["cardinality"] == "MANY_TO_MANY",
      "a qualified cardinality names its class with owl:onClass", links.get("listedOn"))
check("kind" not in types["Equity"]["properties"] and "RESTRICTION_NOT_CARRIED" in codes,
      "owl:hasValue has no form here and is reported", codes)
check("RESTRICTIONS_READ_AS_SHAPES" in codes, "and the report says the restrictions were read as shapes", codes)

# A defined class: owl:equivalentClass with an intersection of a class and restrictions.
defined = oi.import_text(PREFIXES + """
ex:Bond a owl:Class ;
  rdfs:subClassOf [ a owl:Restriction ; owl:onProperty ex:isin ; owl:cardinality 1 ] .
ex:CallableBond a owl:Class ;
  owl:equivalentClass [ a owl:Class ; owl:intersectionOf ( ex:Bond
      [ a owl:Restriction ; owl:onProperty ex:callDate ; owl:someValuesFrom xsd:date ] ) ] .
ex:Perpetual a owl:Class ;
  owl:equivalentClass [ a owl:Restriction ; owl:onProperty ex:maturity ; owl:maxCardinality 0 ] .
""", "turtle", package_id="m").manifest
defined_types = {item["id"]: item for item in defined["object_types"]}
check(defined_types["CallableBond"]["properties"]["isin"]["required"] is True
      and defined_types["CallableBond"]["properties"]["callDate"]["required"] is True
      and defined_types["CallableBond"]["properties"]["callDate"]["base_type"] == "date",
      "a defined class inherits its named member's rules and takes its restrictions", defined_types["CallableBond"]["properties"])
check("maturity" not in defined_types["Perpetual"]["properties"],
      "a maximum cardinality of 0 forbids a property, so it is not declared", defined_types["Perpetual"]["properties"])

# The same restrictions as Protégé saves them, in RDF/XML.
RDFXML = """<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
     xmlns:owl="http://www.w3.org/2002/07/owl#" xml:base="https://example.org/m">
  <owl:Class rdf:about="#Security">
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#isin"/>
      <owl:cardinality rdf:datatype="http://www.w3.org/2001/XMLSchema#nonNegativeInteger">1</owl:cardinality></owl:Restriction></rdfs:subClassOf>
  </owl:Class>
  <owl:Class rdf:about="#Equity">
    <rdfs:subClassOf rdf:resource="#Security"/>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#ticker"/>
      <owl:someValuesFrom rdf:resource="http://www.w3.org/2001/XMLSchema#string"/></owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#issuedBy"/>
      <owl:maxCardinality rdf:datatype="http://www.w3.org/2001/XMLSchema#nonNegativeInteger">1</owl:maxCardinality></owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#issuedBy"/>
      <owl:allValuesFrom rdf:resource="#Issuer"/></owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#listedOn"/>
      <owl:minQualifiedCardinality rdf:datatype="http://www.w3.org/2001/XMLSchema#nonNegativeInteger">1</owl:minQualifiedCardinality>
      <owl:onClass rdf:resource="#Exchange"/></owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#note"/>
      <owl:minCardinality rdf:datatype="http://www.w3.org/2001/XMLSchema#nonNegativeInteger">0</owl:minCardinality></owl:Restriction></rdfs:subClassOf>
    <rdfs:subClassOf><owl:Restriction><owl:onProperty rdf:resource="#kind"/><owl:hasValue>common</owl:hasValue></owl:Restriction></rdfs:subClassOf>
  </owl:Class>
  <owl:Class rdf:about="#Issuer"/>
  <owl:Class rdf:about="#Exchange"/>
  <owl:DatatypeProperty rdf:about="#isin"><rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#string"/></owl:DatatypeProperty>
  <owl:DatatypeProperty rdf:about="#note"><rdfs:domain rdf:resource="#Equity"/>
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#string"/></owl:DatatypeProperty>
  <owl:ObjectProperty rdf:about="#issuedBy"/>
  <owl:ObjectProperty rdf:about="#listedOn"/>
</rdf:RDF>"""
check(oi.import_text(RDFXML, "rdfxml", package_id="m").manifest == result.manifest,
      "the same model saved by Protégé as RDF/XML gives the same manifest")

# A file with no restrictions reads as before.
plain = oi.import_text(PREFIXES + "ex:A a owl:Class .\nex:p a owl:DatatypeProperty ; rdfs:domain ex:A ; rdfs:range xsd:string .\n",
                       "turtle", package_id="m")
check("RESTRICTIONS_READ_AS_SHAPES" not in [note["code"] for note in plain.report["notes"]]
      and plain.manifest["object_types"][0]["properties"]["p"]["required"] is False, "a model with no restrictions is unchanged")

# --- The export states the same rules in OWL's own terms (I30) ------------------------------------------

manifest = {"schema_version": 1, "package_id": "m", "object_types": [
    {"id": "Equity", "display_name": "Equity", "primary_key": "isin",
     "properties": {"isin": {"type": "string", "base_type": "string", "required": True},
                    "tags": {"type": "array", "base_type": "array"},
                    "old": {"type": "string", "base_type": "string", "required": True, "status": "archived"}}}]}
exported = oi.export_manifest(manifest, package_id="m", version="1.0.0", fmt="turtle")
triples = oi.parse_turtle(exported)
functional = {t[0].value for t in triples if t[1].value == oi.RDF_TYPE and t[2] == oi.IRI(oi.OWL + "FunctionalProperty")}
check(functional == {"urn:ontology-platform:package:m:1.0.0:Equity-isin", "urn:ontology-platform:package:m:1.0.0:Equity-old"},
      "I30: a single-valued property is an owl:FunctionalProperty, an array is not", functional)
owl_only = [t for t in triples if not t[1].value.startswith((oi.OP, oi.SH)) and not (isinstance(t[2], oi.IRI) and t[2].value.startswith(oi.SH))]
read_back = oi.triples_to_manifest(owl_only, package_id="m").manifest["object_types"][0]["properties"]
check(read_back["isin"]["required"] is True and read_back["old"]["required"] is False,
      "a reader of the OWL alone, with no SHACL, still finds the required property, and not the archived one", read_back)

print(f"owl restrictions: {passed} checks passed")
