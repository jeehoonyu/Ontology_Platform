"""RDF/XML is read, the one syntax OWL 2 requires a conformant tool to read (I25).

PLAN_MIDTERM_2026-12-24 P10. Many published ontologies, and the default output of Protégé,
are RDF/XML. Until now a file in it had to be converted first. `parse_rdfxml` reads the W3C
RDF 1.1 XML Syntax: node and property elements, property attributes, `rdf:about`, `rdf:ID`,
`rdf:nodeID`, `rdf:resource`, `rdf:datatype`, `xml:lang`, `xml:base`, `rdf:li` and the three
`rdf:parseType`s. The portfolio model `test_ontology_interchange.py` reads from Turtle is
written here again in RDF/XML, and the two must give the same graph and the same package.

  python oms/test_rdfxml_reader.py
"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'rdfxml.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ontology_cli  # noqa: E402
from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def canonical(triples):
    """The triples with each blank node replaced by a label computed from its surroundings, so
    two graphs that differ only in blank node names compare equal (fine for graphs like these,
    where no two blank nodes are indistinguishable)."""
    blanks = {term for triple in triples for term in (triple[0], triple[2]) if isinstance(term, oi.BNode)}
    labels = {blank: "" for blank in blanks}

    def show(term):
        if isinstance(term, oi.BNode):
            return "_:" + labels[term]
        if isinstance(term, oi.IRI):
            return f"<{term.value}>"
        return f'"{term.lexical}"^^{term.datatype}@{term.language}'

    for _ in range(6):
        labels = {blank: hashlib.sha256("|".join(sorted(
            [f"out {show(p)} {show(o)}" for s, p, o in triples if s == blank]
            + [f"in {show(s)} {show(p)}" for s, p, o in triples if o == blank])).encode()).hexdigest()[:16]
            for blank in blanks}
    return sorted((show(s), show(p), show(o)) for s, p, o in triples)


TURTLE = (HERE / "test_ontology_interchange.py").read_text()
TURTLE = TURTLE[TURTLE.index("FOREIGN = r'''") + len("FOREIGN = r'''"):]
TURTLE = TURTLE[:TURTLE.index("'''")]

RDFXML = '''<?xml version="1.0" encoding="UTF-8"?>
<!-- The portfolio model of test_ontology_interchange.py, as Protégé would save it. -->
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xmlns:owl="http://www.w3.org/2002/07/owl#"
         xmlns:sh="http://www.w3.org/ns/shacl#"
         xmlns:pf="https://example.org/portfolio#"
         xml:base="https://example.org/portfolio">
  <owl:Ontology rdf:about="https://example.org/portfolio">
    <owl:imports rdf:resource="https://example.org/common"/>
  </owl:Ontology>
  <owl:Class rdf:ID="Asset">
    <rdfs:label xml:lang="en">Asset</rdfs:label>
    <rdfs:label xml:lang="fr">Actif</rdfs:label>
    <rdfs:comment>Anything held,
for a reason.</rdfs:comment>
  </owl:Class>
  <owl:Class rdf:about="#Equity" rdfs:label="Equity">
    <rdfs:subClassOf rdf:resource="#Asset"/>
  </owl:Class>
  <rdf:Description rdf:about="https://example.org/portfolio#Bond">
    <rdf:type rdf:resource="http://www.w3.org/2002/07/owl#Class"/>
    <rdfs:subClassOf rdf:resource="https://example.org/portfolio#Asset"/>
  </rdf:Description>
  <owl:Class rdf:about="#Portfolio"/>
  <rdfs:Class rdf:about="#Issuer"/>
  <owl:DatatypeProperty rdf:about="#name">
    <rdfs:domain rdf:resource="#Asset"/>
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#string"/>
  </owl:DatatypeProperty>
  <owl:DatatypeProperty rdf:about="#couponRate">
    <rdfs:domain rdf:resource="#Bond"/>
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#decimal"/>
  </owl:DatatypeProperty>
  <rdf:Description rdf:about="#weight">
    <rdfs:domain rdf:resource="#Portfolio"/>
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#double"/>
  </rdf:Description>
  <owl:DatatypeProperty rdf:about="#note">
    <rdfs:domain>
      <rdf:Description>
        <owl:unionOf rdf:parseType="Collection">
          <rdf:Description rdf:about="#Equity"/>
          <rdf:Description rdf:about="#Bond"/>
        </owl:unionOf>
      </rdf:Description>
    </rdfs:domain>
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#string"/>
  </owl:DatatypeProperty>
  <owl:DatatypeProperty rdf:about="#orphan">
    <rdfs:range rdf:resource="http://www.w3.org/2001/XMLSchema#string"/>
  </owl:DatatypeProperty>
  <owl:DatatypeProperty rdf:about="#rating">
    <rdfs:domain rdf:resource="#Bond"/>
    <rdfs:range rdf:resource="https://example.org/types#Rating"/>
  </owl:DatatypeProperty>
  <owl:ObjectProperty rdf:about="#holds">
    <rdfs:domain rdf:resource="#Portfolio"/>
    <rdfs:range rdf:resource="#Asset"/>
  </owl:ObjectProperty>
  <owl:ObjectProperty rdf:about="#heldBy">
    <owl:inverseOf rdf:resource="#holds"/>
    <rdfs:domain rdf:resource="#Asset"/>
    <rdfs:range rdf:resource="#Portfolio"/>
  </owl:ObjectProperty>
  <owl:ObjectProperty rdf:about="#issuedBy">
    <rdf:type rdf:resource="http://www.w3.org/2002/07/owl#FunctionalProperty"/>
    <rdfs:domain rdf:resource="#Bond"/>
    <rdfs:range rdf:resource="#Issuer"/>
  </owl:ObjectProperty>
  <sh:NodeShape rdf:about="#EquityShape">
    <sh:targetClass rdf:resource="#Equity"/>
    <sh:property rdf:parseType="Resource">
      <sh:path rdf:resource="#ticker"/>
      <sh:datatype rdf:resource="http://www.w3.org/2001/XMLSchema#string"/>
      <sh:minCount rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">1</sh:minCount>
      <sh:maxCount rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">1</sh:maxCount>
      <sh:pattern>^[A-Z]+$</sh:pattern>
      <sh:flags>i</sh:flags>
      <sh:name>Ticker symbol</sh:name>
    </sh:property>
    <sh:property rdf:parseType="Resource">
      <sh:path rdf:resource="#shares"/>
      <sh:datatype rdf:resource="http://www.w3.org/2001/XMLSchema#integer"/>
      <sh:minInclusive rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">0</sh:minInclusive>
    </sh:property>
    <sh:property rdf:parseType="Resource">
      <sh:path rdf:resource="#price"/>
      <sh:datatype rdf:resource="http://www.w3.org/2001/XMLSchema#decimal"/>
      <sh:minExclusive rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">0</sh:minExclusive>
    </sh:property>
    <sh:property rdf:parseType="Resource">
      <sh:path rdf:resource="#board"/>
      <sh:in rdf:parseType="Resource">
        <rdf:first>NYSE</rdf:first>
        <rdf:rest rdf:parseType="Resource">
          <rdf:first>NASDAQ</rdf:first>
          <rdf:rest rdf:resource="http://www.w3.org/1999/02/22-rdf-syntax-ns#nil"/>
        </rdf:rest>
      </sh:in>
    </sh:property>
    <sh:property rdf:parseType="Resource">
      <sh:path rdf:parseType="Collection">
        <rdf:Description rdf:about="#issuedBy"/>
        <rdf:Description rdf:about="#name"/>
      </sh:path>
    </sh:property>
    <sh:property>
      <sh:PropertyShape rdf:nodeID="primary"/>
    </sh:property>
  </sh:NodeShape>
  <rdf:Description rdf:nodeID="primary">
    <sh:path rdf:resource="#primaryIssuer"/>
    <sh:class rdf:resource="#Issuer"/>
    <sh:maxCount rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">1</sh:maxCount>
  </rdf:Description>
  <pf:Equity rdf:about="#apple" pf:ticker="AAPL"/>
</rdf:RDF>
'''

# --- 1. The same graph as the Turtle ---------------------------------------------------------------

from_turtle = oi.parse_turtle(TURTLE)
from_xml = oi.parse_rdfxml(RDFXML)
# The RDF/XML names the one property shape that Turtle writes inline, and types it; that one
# triple is the only difference by construction.
typed_shape = [t for t in from_xml if t[1].value == oi.RDF_TYPE and t[2] == oi.IRI(oi.SH + "PropertyShape")]
check(len(typed_shape) == 1, "the named property shape is typed once", typed_shape)
graph_xml = canonical([t for t in from_xml if t not in typed_shape])
graph_ttl = canonical(from_turtle)
check(graph_xml == graph_ttl, "I25: the RDF/XML reads as the same graph as the Turtle",
      (sorted(set(graph_xml) - set(graph_ttl))[:6], sorted(set(graph_ttl) - set(graph_xml))[:6]))

# --- 2. And as the same package ------------------------------------------------------------------

turtle_import = oi.import_text(TURTLE, "turtle", package_id="portfolio")
xml_import = oi.import_text(RDFXML, "rdfxml", package_id="portfolio")
check(xml_import.manifest == turtle_import.manifest, "the two files give the same manifest",
      (xml_import.manifest, turtle_import.manifest))
check(sorted(note["code"] for note in xml_import.report["notes"]) == sorted(note["code"] for note in turtle_import.report["notes"]),
      "and report the same things they could not carry over")

# --- 3. The syntax, piece by piece -----------------------------------------------------------------

HEAD = ('<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:ex="http://ex.org/" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema#" xml:base="http://ex.org/doc">')


def read(body):
    return oi.parse_rdfxml(HEAD + body + "</rdf:RDF>")


def objects(triples, predicate):
    return [t[2] for t in triples if t[1].value == predicate]


triples = read('<rdf:Description rdf:about="a"><ex:items><rdf:Bag><rdf:li>one</rdf:li><rdf:li>two</rdf:li></rdf:Bag></ex:items></rdf:Description>')
check(objects(triples, oi.RDF + "_1") == [oi.Literal("one")] and objects(triples, oi.RDF + "_2") == [oi.Literal("two")],
      "rdf:li numbers its items", triples)
check((oi.IRI("http://ex.org/a"), oi.IRI("http://ex.org/items")) in [(t[0], t[1]) for t in triples], "a relative IRI resolves against xml:base")
triples = read('<rdf:Description rdf:ID="b" xml:lang="EN"><ex:said>hello</ex:said><ex:said xml:lang="">plain</ex:said></rdf:Description>')
check(triples[0][0] == oi.IRI("http://ex.org/doc#b"), "rdf:ID is a fragment of the base", triples)
check(objects(triples, "http://ex.org/said") == [oi.Literal("hello", oi.RDF_LANG_STRING, "en"), oi.Literal("plain")],
      "xml:lang tags a literal, lower-cased, and an empty one clears it", triples)
triples = read('<rdf:Description rdf:about="c"><ex:n rdf:datatype="http://www.w3.org/2001/XMLSchema#integer">5</ex:n>'
               '<ex:xml rdf:parseType="Literal"><b>bold</b> text</ex:xml></rdf:Description>')
check(objects(triples, "http://ex.org/n") == [oi.Literal("5", oi.XSD + "integer")], "rdf:datatype types a literal", triples)
check(objects(triples, "http://ex.org/xml")[0].datatype == oi.RDF + "XMLLiteral"
      and "<b" in objects(triples, "http://ex.org/xml")[0].lexical, "parseType Literal keeps the XML", triples)
triples = read('<rdf:Description rdf:about="d"><ex:knows ex:name="Ada"/></rdf:Description>')
check(len(triples) == 2 and isinstance(triples[0][2], oi.BNode) and triples[1] == (triples[0][2], oi.IRI("http://ex.org/name"), oi.Literal("Ada")),
      "property attributes on an empty property element describe a new blank node", triples)
triples = read('<rdf:Description rdf:about="e"><ex:list rdf:parseType="Collection"/></rdf:Description>')
check(triples == [(oi.IRI("http://ex.org/e"), oi.IRI("http://ex.org/list"), oi.IRI(oi.RDF_NIL))], "an empty collection is rdf:nil", triples)
triples = oi.parse_rdfxml('<ex:Thing xmlns:ex="http://ex.org/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" rdf:about="http://ex.org/t"/>')
check(triples == [(oi.IRI("http://ex.org/t"), oi.IRI(oi.RDF_TYPE), oi.IRI("http://ex.org/Thing"))], "a document may be a single node element")

for label, text, phrase in (
        # Plain abbreviations are read since I49 (test_rdfxml_entities.py); one that nests another is not.
        ("a DOCTYPE", '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/>', "DOCTYPE"),
        ("an entity", '<!ENTITY x SYSTEM "file:///etc/passwd">', "DOCTYPE"),
        ("broken XML", HEAD + "<rdf:Description>", "well-formed"),
        ("an element with no namespace", HEAD + "<thing/></rdf:RDF>", "no namespace"),
        ("deep nesting", HEAD + '<rdf:Description><ex:p>' * 70 + '<rdf:Description/>' + '</ex:p></rdf:Description>' * 70 + "</rdf:RDF>", "deeper"),
        ("too large", " " * (oi.MAX_INPUT_BYTES + 1), "larger")):
    try:
        oi.parse_rdfxml(text)
        check(False, f"{label} is refused")
    except oi.InterchangeError as exc:
        check(phrase in str(exc), f"{label} is refused", str(exc))

# --- 4. Through the routes and the CLI -------------------------------------------------------------

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
created = client.post("/ontology-packages", json={"id": "portfolio", "display_name": "Portfolio", "owning_project_id": "default",
                                                   "organization_id": "default"})
check(created.status_code == 201, "create a package", created.text[:300])
imported = client.post("/ontology-packages/portfolio/versions/import-rdf", json={"version": "1.0.0", "format": "rdfxml", "content": RDFXML})
check(imported.status_code == 201 and imported.json()["validation"]["status"] == "PASS", "POST import-rdf reads RDF/XML", imported.text[:400])
records = client.post("/ontology-packages/rdf/records", json={"format": "rdfxml", "content": RDFXML})
check(records.status_code == 200 and records.json()["records"]["Equity"][0]["ticker"] == "AAPL",
      "and the record conversion reads its individuals", records.text[:400])
check(ontology_cli._rdf_format(Path("model.owl"), None, reading=True) == "rdfxml"
      and ontology_cli._rdf_format(Path("model.rdf"), None, reading=True) == "rdfxml"
      and ontology_cli._rdf_format(Path("model.owl"), None) == "rdfxml",
      "the CLI reads .owl and .rdf as RDF/XML, and since I42 writes it too")

print(f"rdfxml reader: {passed} checks passed")
