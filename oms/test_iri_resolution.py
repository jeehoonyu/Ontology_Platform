"""Relative IRIs are resolved as RFC 3986 says, in every reader (I66).

PLAN_MIDTERM_2026-12-24 P49. The Turtle reader joined a relative IRI to its base by cutting the
base at its last slash, so `../g`, `/g`, `//g` and `?y` came out wrong; RDF/XML used Python's
urljoin, which leaves a `urn:` or `tag:` base unresolved; and JSON-LD ignored `@base` and named
nodes through `@vocab`, so a node `"@id": "kettle"` on a schema.org page became the schema.org
term `http://schema.org/kettle`. One resolver, RFC 3986 section 5.2, now serves all three, and a
JSON-LD node id is a compact IRI, an absolute IRI, or relative to `@base`, never `@vocab`.

  python oms/test_iri_resolution.py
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


# RFC 3986 section 5.4, every example, normal and abnormal.
BASE = "http://a/b/c/d;p?q"
EXAMPLES = {
    "g:h": "g:h", "g": "http://a/b/c/g", "./g": "http://a/b/c/g", "g/": "http://a/b/c/g/", "/g": "http://a/g",
    "//g": "http://g", "?y": "http://a/b/c/d;p?y", "g?y": "http://a/b/c/g?y", "#s": "http://a/b/c/d;p?q#s",
    "g#s": "http://a/b/c/g#s", "g?y#s": "http://a/b/c/g?y#s", ";x": "http://a/b/c/;x", "g;x": "http://a/b/c/g;x",
    "g;x?y#s": "http://a/b/c/g;x?y#s", "": "http://a/b/c/d;p?q", ".": "http://a/b/c/", "./": "http://a/b/c/",
    "..": "http://a/b/", "../": "http://a/b/", "../g": "http://a/b/g", "../..": "http://a/", "../../": "http://a/",
    "../../g": "http://a/g",
    "../../../g": "http://a/g", "../../../../g": "http://a/g", "/./g": "http://a/g", "/../g": "http://a/g",
    "g.": "http://a/b/c/g.", ".g": "http://a/b/c/.g", "g..": "http://a/b/c/g..", "..g": "http://a/b/c/..g",
    "./../g": "http://a/b/g", "./g/.": "http://a/b/c/g/", "g/./h": "http://a/b/c/g/h", "g/../h": "http://a/b/c/h",
    "g;x=1/./y": "http://a/b/c/g;x=1/y", "g;x=1/../y": "http://a/b/c/y", "g?y/./x": "http://a/b/c/g?y/./x",
    "g?y/../x": "http://a/b/c/g?y/../x", "g#s/./x": "http://a/b/c/g#s/./x", "g#s/../x": "http://a/b/c/g#s/../x",
    "http:g": "http:g",
}
wrong = {reference: oi.resolve_iri(BASE, reference) for reference, expected in EXAMPLES.items()
         if oi.resolve_iri(BASE, reference) != expected}
check(not wrong, f"all {len(EXAMPLES)} examples of RFC 3986 section 5.4", wrong)
check(oi.resolve_iri("urn:example:a/b", "c") == "urn:example:a/c"
      and oi.resolve_iri("tag:example.org,2026:models/v1/", "../v2/x") == "tag:example.org,2026:models/v2/x",
      "a scheme Python's urljoin does not know is resolved alike")
check(oi.resolve_iri("http://h", "x") == "http://h/x", "a base with an authority and no path")
check(oi.resolve_iri(None, "../x") == "../x", "with no base a reference is kept as it is")

TURTLE = """@base <http://example.org/models/finance/v2/> .
<../shared#Party> <http://www.w3.org/2000/01/rdf-schema#label> "party" .
</root> <?view=all> <//other.example/x> .
"""
subjects = {(subject.value, predicate.value, getattr(obj, "value", None)) for subject, predicate, obj in oi.parse_turtle(TURTLE)}
check(("http://example.org/models/finance/shared#Party", "http://www.w3.org/2000/01/rdf-schema#label", None) in
      {(s, p, None) for s, p, _ in subjects}, "Turtle: ../ climbs one segment", subjects)
check(("http://example.org/root", "http://example.org/models/finance/v2/?view=all", "http://other.example/x") in subjects,
      "Turtle: an absolute path, a query and a network path", subjects)

RDFXML = """<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xml:base="urn:example:models/finance/">
  <rdf:Description rdf:about="../shared/Party"><rdfs:label>party</rdfs:label></rdf:Description>
</rdf:RDF>
"""
check([subject.value for subject, _, _ in oi.parse_rdfxml(RDFXML)] == ["urn:example:models/shared/Party"],
      "RDF/XML: an xml:base in a urn: scheme", oi.parse_rdfxml(RDFXML))

PAGE = {"@context": {"@vocab": "http://schema.org/", "@base": "https://shop.example/catalog/", "ex": "https://ex.example/"},
        "@graph": [{"@id": "kettle", "@type": "Product", "name": "Kettle", "isRelatedTo": {"@id": "../brands/acme"}},
                   {"@id": "ex:tea", "@type": "Product", "name": "Tea"}]}
triples = oi.parse_jsonld(json.dumps(PAGE))
nodes = {subject.value for subject, _, _ in triples}
check(nodes == {"https://shop.example/catalog/kettle", "https://ex.example/tea"},
      "JSON-LD: a node id is relative to @base or a compact IRI, not a @vocab term", nodes)
related = [obj.value for _, predicate, obj in triples if predicate.value == "http://schema.org/isRelatedTo"]
check(related == ["https://shop.example/brands/acme"], "JSON-LD: a reference to a node likewise", related)
types = {obj.value for _, predicate, obj in triples if predicate.value == oi.RDF_TYPE}
check(types == {"http://schema.org/Product"}, "JSON-LD: types still take @vocab", types)
alone = oi.parse_jsonld(json.dumps({"@context": {"@vocab": "http://schema.org/"}, "@id": "kettle", "@type": "Product"}))
check({subject.value for subject, _, _ in alone} == {"kettle"}, "JSON-LD with no @base keeps a relative id as it is", alone)

# Review of P49: the dot-segment step copied the rest of the path at each segment, so one long
# IRI under a base took seconds to minutes (a 4 KB RDF/XML file, through an entity, 17 s).
import time  # noqa: E402
started = time.perf_counter()
for reference in ("http://h/" + "a/" * 640000, "http://h/" + "a/./" * 400000 + "/.", "x/../" * 400000 + ".."):
    oi.resolve_iri("http://x/y/", reference)
check(time.perf_counter() - started < 3, "a long IRI resolves in linear time", time.perf_counter() - started)
# Text before a colon that is not a scheme is part of the path, not dropped: two such nodes
# stay two.
check(oi.resolve_iri("http://ex.org/d/", "a_b:c") == "http://ex.org/d/a_b:c"
      and oi.resolve_iri("http://ex.org/d/", "x_y:c") == "http://ex.org/d/x_y:c", "a_b:c keeps its first segment")
mixed = oi.parse_jsonld(json.dumps({"@context": {"@base": "http://ex.org/d/", "fnd": {"@id": "http://fibo.example/fnd/"}},
                                    "@graph": [{"@id": "fnd:A", "http://ex.org/p": "1"}, {"@id": "other_x:A", "http://ex.org/p": "2"}]}))
check({subject.value for subject, _, _ in mixed} == {"http://fibo.example/fnd/A", "http://ex.org/d/other_x:A"},
      "a prefix given as a term definition expands, and an undeclared one stays apart", mixed)

print(f"test_iri_resolution: {passed} checks passed")
