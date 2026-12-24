"""SHACL unions of classes or of datatypes are imported (I67).

PLAN_MIDTERM_2026-12-24 P50. QUDT's SHACL schema (the shapes it publishes without OWL) gives 53
property shapes an `sh:or`, and every one was reported as having no manifest form. Two kinds have
one, and 23 of QUDT's are of them: a union of classes (`sh:or ([sh:class qudt:Datatype] [sh:class qudt:EnumeratedValue])`)
is a link to each class, and a union of datatypes whose values one base type holds
(`[sh:datatype xsd:integer] [sh:datatype xsd:decimal]`, or QUDT's named `qudt:TextTypeUnion` of
plain, HTML and LaTeX strings) is a property of that type. `sh:xone` is read alike. A union
mixing classes and datatypes, or text and numbers, is still reported (30 of QUDT's, 25 of them
its `NumericTypeUnion`, which allows text as well as numbers). A shape that is also the class it
targets, as QUDT writes them, is now read once rather than twice. `sh:hasValue` on a property
that holds one value here (no `sh:maxCount` above 1, so 14 of QUDT's 16, the literal ones) is that value,
required and the only one allowed. A list may now be named by
an IRI, as QUDT names its unions, not only be a blank node.

  python oms/test_shacl_unions.py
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


SHAPES = """@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix q: <https://q.example/> .
q:Datatype a sh:NodeShape ; sh:targetClass q:Datatype .
q:Enumerated a sh:NodeShape ; sh:targetClass q:Enumerated .
q:Citation a sh:NodeShape ; sh:targetClass q:Citation .
q:TextUnion a rdf:List ; rdf:first [ sh:datatype xsd:string ] ; rdf:rest ( [ sh:datatype rdf:HTML ] [ sh:datatype q:LatexString ] ) .
q:Unit a sh:NodeShape ; sh:targetClass q:Unit ;
  sh:property [ sh:path q:datatype ; sh:or ( [ sh:class q:Datatype ] [ sh:class q:Enumerated ] ) ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:exponent ; sh:or ( [ sh:datatype xsd:integer ] [ sh:datatype xsd:decimal ] ) ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:scale ; sh:xone ( [ sh:datatype xsd:int ] [ sh:datatype xsd:double ] ) ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:description ; sh:or q:TextUnion ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:informativeReference ; sh:or ( [ sh:datatype xsd:anyURI ] [ sh:class q:Citation ] ) ] ;
  sh:property [ sh:path q:bound ; sh:or ( [ sh:datatype xsd:string ] [ sh:datatype xsd:decimal ] ) ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:abbreviation ; sh:datatype xsd:string ; sh:hasValue "SI32" ; sh:maxCount 1 ] ;
  sh:property [ sh:path q:tag ; sh:datatype xsd:string ; sh:hasValue "unit" ; sh:maxCount 3 ] .
"""
result = oi.import_text(SHAPES, "turtle", package_id="units")
manifest = result.manifest
unit = next(item for item in manifest["object_types"] if item["id"] == "Unit")
links = sorted((link["id"], link["target_object_type_id"], link["cardinality"]) for link in manifest["link_types"]
               if link["source_object_type_id"] == "Unit")
check(links == [("datatype", "Datatype", "MANY_TO_ONE"), ("datatype_Unit_Enumerated", "Enumerated", "MANY_TO_ONE")],
      "a union of classes is a link to each", links)
check(unit["properties"]["exponent"]["base_type"] == "decimal", "integer or decimal is decimal", unit["properties"]["exponent"])
check(unit["properties"]["scale"]["base_type"] == "double", "sh:xone of int or double is double", unit["properties"]["scale"])
check(unit["properties"]["description"]["base_type"] == "string", "a named union of three kinds of text is text",
      unit["properties"]["description"])
notes = [(note["subject"], note["message"]) for note in result.report["notes"] if note["code"] == "CONSTRAINT_NOT_CARRIED"]
check(sorted(subject.rsplit("/", 1)[1] for subject, _ in notes) == ["bound", "datatype", "informativeReference", "tag"],
      "a union of text and a number, or of a datatype and a class, is still reported, and so is a fixed value among several "
      "and a one-value count shared by two links", notes)
check(unit["properties"]["abbreviation"].get("enum") == ["SI32"] and unit["properties"]["abbreviation"]["required"],
      "a fixed value of a one-value property is required and the only one allowed", unit["properties"]["abbreviation"])
check("informativeReference" not in {link["id"] for link in manifest["link_types"]},
      "and a mixed union makes no link", manifest["link_types"])

# Review of P50.
HEAD = SHAPES.split("q:Datatype a sh:NodeShape")[0] + "q:A a sh:NodeShape ; sh:targetClass q:A .\nq:B a sh:NodeShape ; sh:targetClass q:B .\n"


def unit_of(body):
    found = oi.import_text(HEAD + body, "turtle", package_id="t")
    props = {name: spec for name, spec in next(item for item in found.manifest["object_types"] if item["id"] == "U")["properties"].items()
             if name != "id"}
    reported = sorted({note["subject"].rsplit("/", 1)[1] for note in found.report["notes"] if note["code"] == "CONSTRAINT_NOT_CARRIED"})
    return props, reported, found.manifest


props, reported, _ = unit_of('q:U a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:n ; sh:hasValue 5 ] .')
check("enum" not in props["n"] and reported == ["n"], "a fixed number on a text property is reported, not an enum no value meets", props)
props, reported, _ = unit_of('q:S1 a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:tag ; sh:datatype xsd:string ; sh:hasValue "u" ] .\n'
                             'q:S2 a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:tag ; sh:datatype xsd:string ; sh:maxCount 3 ] .\n'
                             'q:U a sh:NodeShape ; sh:targetClass q:U .')
check(props["tag"]["base_type"] == "array" and "enum" not in props["tag"] and reported == ["tag"],
      "a fixed value is settled once every shape is read, so a list made a list later takes none", props)
props, reported, _ = unit_of('q:U a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:n ; '
                             'sh:or ([ sh:datatype xsd:integer ; sh:minInclusive 0 ] [ sh:datatype xsd:integer ; sh:pattern "^9" ]) ] .')
check(props["n"]["base_type"] == "string" and reported == ["n"], "an alternative with more than its datatype is no simple union", props)
props, reported, union_manifest = unit_of('q:U a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:r ; '
                                    'sh:or ([ sh:class q:A ] [ sh:class q:B ]) ; sh:maxCount 1 ; sh:node q:X ] .')
check(len(union_manifest["link_types"]) == 2 and reported == ["r"], "a class union's other constraints and its shared count are reported", reported)
props, reported, _ = unit_of('q:U a sh:NodeShape ; sh:targetClass q:U ; sh:property [ sh:path q:n ; sh:or ([ sh:datatype xsd:integer ] [ sh:datatype xsd:long ]) ] ;'
                             ' sh:property [ sh:path q:w ; sh:or ([ sh:datatype q:Weird ]) ] .')
unknown = [note["subject"].rsplit("/", 1)[1] for note in oi.import_text(HEAD + 'q:U a sh:NodeShape ; sh:targetClass q:U ; '
           'sh:property [ sh:path q:w ; sh:or ([ sh:datatype q:Weird ]) ] .', "turtle", package_id="t").report["notes"] if note["code"] == "UNKNOWN_DATATYPE"]
check(props["n"]["base_type"] == "long" and props["n"]["type"] == "integer" and props["w"]["base_type"] == "string" and unknown == ["w"],
      "whole-number types stay whole numbers, and an unknown datatype in a union is read as text and said so", (props, unknown))

# The manifest goes back out as Turtle and reads back with the same links and property types.
again = oi.import_text(oi.export_manifest(manifest, package_id="units", version="1.0.0", fmt="turtle"), "turtle",
                       package_id="units").manifest
check({link["id"] for link in again["link_types"]} == {link["id"] for link in manifest["link_types"]}, "the export reads back with the same links",
      again["link_types"])
back_unit = next(item for item in again["object_types"] if item["id"] == "Unit")
check({name: spec["base_type"] for name, spec in back_unit["properties"].items()}
      == {name: spec["base_type"] for name, spec in unit["properties"].items()}, "and the same property types", back_unit)

print(f"test_shacl_unions: {passed} checks passed")
