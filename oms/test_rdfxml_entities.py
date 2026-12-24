"""RDF/XML that abbreviates its namespaces with entities is read, and nothing else in a DOCTYPE (I49).

PLAN_MIDTERM_2026-12-24 P33. Protégé, and the EDM Council's FIBO in every one of its files, open
with `<!DOCTYPE rdf:RDF [<!ENTITY owl "http://…#"> …]>` and write `&owl;Class`. The reader refused
any DOCTYPE, so no FIBO module could be read. Now the internal subset is read when it holds only
comments and entities whose values are plain text; an entity that refers to another (the
"billion laughs"), a parameter or external entity, any other declaration, a redefined XML entity
and an expansion past the input limit are still refused, without the standard library expanding
anything.

  python oms/test_rdfxml_entities.py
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


def refused(text):
    try:
        oi.parse_rdfxml(text)
    except oi.InterchangeError as exc:
        return str(exc)
    return None


BODY = """<rdf:RDF xmlns:rdf="&rdf;" xmlns:rdfs="&rdfs;" xmlns:owl="&owl;" xml:base="https://example.org/fibo-like/">
  <owl:Class rdf:about="&ex;LegalPerson"><rdfs:label>legal person</rdfs:label></owl:Class>
  <owl:DatatypeProperty rdf:about="&ex;hasLegalName">
    <rdfs:domain rdf:resource="&ex;LegalPerson"/><rdfs:range rdf:resource="&xsd;string"/>
  </owl:DatatypeProperty>
  <rdf:Description rdf:about="&ex;note"><rdfs:comment><![CDATA[keep &ex; as written]]></rdfs:comment></rdf:Description>
</rdf:RDF>"""
SUBSET = """
\t<!-- namespaces -->
\t<!ENTITY ex "https://example.org/fibo-like/">
\t<!ENTITY owl "http://www.w3.org/2002/07/owl#">
\t<!ENTITY rdf "http://www.w3.org/1999/02/22-rdf-syntax-ns#">
\t<!ENTITY rdfs 'http://www.w3.org/2000/01/rdf-schema#'>
\t<!ENTITY xsd "http://www.w3.org/2001/XMLSchema#">
"""


def document(subset=SUBSET, body=BODY):
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE rdf:RDF [{subset}]>\n{body}'


manifest = oi.import_text(document(), "rdfxml", package_id="fibo_like").manifest
person = next(item for item in manifest["object_types"] if item["id"] == "LegalPerson")
check(person["display_name"] == "legal person" and person["properties"]["hasLegalName"]["base_type"] == "string",
      "I49: a FIBO-shaped file is read with its entities expanded", person)
comment = [triple for triple in oi.parse_rdfxml(document()) if triple[1].value.endswith("comment")]
check(comment and comment[0][2].lexical == "keep &ex; as written", "a CDATA section's text is left as written", comment)

laughs = '\n<!ENTITY a "ha">\n<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">\n'
check(refused(document(SUBSET + laughs)), "an entity that refers to another is refused")
check(refused(document(SUBSET + '<!ENTITY secret SYSTEM "file:///etc/passwd">')), "an external entity is refused")
check(refused(document(SUBSET + '<!ENTITY % p "x">')), "a parameter entity is refused")
check(refused(document(SUBSET + '<!ELEMENT rdf:RDF ANY>')), "any other declaration is refused")
check(refused(document(SUBSET + '<!ENTITY amp "x">')), "an XML entity redefined is refused")
check(refused(document(SUBSET + '<!ENTITY tag "<b>">')), "an entity that would add markup is refused")
check(refused(document(body=BODY.replace("&ex;LegalPerson", "&undeclared;LegalPerson", 1))), "an undeclared entity is refused")
big = '<!ENTITY big "' + "x" * 2000 + '">'
many = "".join(f'<rdfs:comment>&big;</rdfs:comment>' for _ in range(11000))
flood = document(SUBSET + big, BODY.replace("<rdfs:label>legal person</rdfs:label>", many))
message = refused(flood)
check(message and "expanded" in message and len(flood) < oi.MAX_INPUT_BYTES, "an expansion past four times the input limit is refused", message)
# I63: a file under the input limit that its abbreviations lengthen past it, as FIBO's list of
# markets is, is read.
long_doc = document(SUBSET + '<!ENTITY long "' + "https://example.org/" + "x" * 1900 + '/">',
                    BODY.replace("<rdfs:label>legal person</rdfs:label>", "".join("<rdfs:seeAlso rdf:resource=\"&long;\"/>" for _ in range(3000))))
check(len(long_doc.encode()) < oi.MAX_INPUT_BYTES and not refused(long_doc), "a file its abbreviations lengthen past 5 MB is read")
check(refused('<!DOCTYPE rdf:RDF SYSTEM "http://example.org/x.dtd">\n' + BODY), "a document type with no internal subset is refused")

# Review fixes: a run of comments with no DOCTYPE does not slow the reader (each part of the
# pattern matches one way only), and a CDATA marker inside a comment hides nothing.
import time  # noqa: E402
started = time.monotonic()
oi._expand_prefix_entities("<!-- a -- b -->" * 40 + "<rdf:RDF/>")
check(time.monotonic() - started < 0.5, "forty comments and no DOCTYPE are read at once")
hidden = document(body="<!-- <![CDATA[ -->\n" + BODY + "\n<!-- ]]> -->")
check(oi.import_text(hidden, "rdfxml", package_id="fibo_like").manifest["object_types"], "a CDATA marker in a comment hides no reference")

# Review of P46: the ceiling held each file, but a set of 500 files could each grow to it. The
# files of one set now share one allowance: three files that grow by 9 MB each are refused
# together, though each alone is read.
nine = document(SUBSET + big, BODY.replace("<rdfs:label>legal person</rdfs:label>",
                                           "".join("<rdfs:comment>&big;</rdfs:comment>" for _ in range(4500))))
check(not refused(nine), "one file that grows by 9 MB is read")
try:
    oi.parse_files([(nine, "rdfxml")] * 3)
    together = None
except oi.InterchangeError as exc:
    together = str(exc)
check(together and "together" in together and "File 3" in together, "three of them in one set are refused", together)
check(len(oi.parse_files([(nine, "rdfxml")] * 2)) > 0, "and two are read")

print(f"rdfxml entities: {passed} checks passed")
