"""A package version is exported as RDF/XML too (I42).

PLAN_MIDTERM_2026-12-24 P26. OWL 2 names RDF/XML as the one syntax every conformant tool must
read, and some older tools read nothing else; the export wrote Turtle and JSON-LD only. It now
writes RDF/XML from the same statements, and the platform's own reader, the route and the CLI
read it back to the same package.

  python oms/test_rdfxml_writer.py
"""
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'rdfxml_writer.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import ontology_interchange as oi  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


manifest = {"schema_version": 1, "package_id": "desk", "object_types": [
    {"id": "Trade", "display_name": 'Trade <&> "quoted"', "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True, "pattern": "^[A-Z]{3}$", "unique": True},
                    "quantity": {"type": "integer", "base_type": "integer", "exclusive_minimum": 0},
                    "start": {"type": "string", "base_type": "date", "less_than": "end"},
                    "end": {"type": "string", "base_type": "date"},
                    "side": {"type": "string", "base_type": "string", "enum": ["BUY", "SELL"], "description": "Täglich, ünïcode"}}},
    {"id": "Venue", "display_name": "Venue", "primary_key": "mic",
     "properties": {"mic": {"type": "string", "base_type": "string", "required": True}}}],
    "link_types": [{"id": "at", "display_name": "at", "source_object_type_id": "Trade", "target_object_type_id": "Venue",
                    "cardinality": "MANY_TO_ONE"}],
    "reference_data": [{"object_type_id": "Venue", "rows": [{"mic": "XNYS"}]}]}

xml = oi.export_manifest(manifest, package_id="desk", version="1.0.0", fmt="rdfxml")
root = ET.fromstring(xml.encode("utf-8"))
check(root.tag == "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF", "I42: the export is well-formed RDF/XML", xml[:200])
turtle = oi.export_manifest(manifest, package_id="desk", version="1.0.0", fmt="turtle")
def shape(triples):
    """The statements with each blank node's label hidden, since the two syntaxes name them differently."""
    hide = lambda term: "_:b" if isinstance(term, oi.BNode) else repr(term)  # noqa: E731
    return sorted((hide(s), hide(p), hide(o)) for s, p, o in triples)


check(shape(oi.parse_rdfxml(xml)) == shape(oi.parse_turtle(turtle)),
      "it states the statements the Turtle export does", (len(oi.parse_rdfxml(xml)), len(oi.parse_turtle(turtle))))
check(oi.import_text(xml, "rdfxml", package_id="desk").manifest == oi.import_text(turtle, "turtle", package_id="desk").manifest,
      "and reads back to the same package")
standard = [triple for triple in oi.parse_rdfxml(xml) if not triple[1].value.startswith(oi.OP)]
code = oi.triples_to_manifest(standard, package_id="desk").manifest["object_types"][0]["properties"]["code"]
check(code.get("unique") is True and code.get("pattern") == "^[A-Z]{3}$", "a reader of the standard statements alone gets the rules", code)
try:
    oi.to_rdfxml([(oi.IRI("https://example.org/a"), oi.IRI("https://example.org/p/1bad"), oi.Literal("x"))])
    check(False, "a predicate with no XML name is refused")
except oi.InterchangeError:
    check(True, "a predicate with no XML name is refused rather than written wrongly")

control = {**manifest, "object_types": [{**manifest["object_types"][1], "description": "bell\x07 inside"}]}
try:
    oi.export_manifest(control, package_id="desk", version="1.0.0", fmt="rdfxml")
    check(False, "a control character is refused")
except oi.InterchangeError as exc:
    check("control character" in str(exc), "a control character, which XML 1.0 cannot carry, is refused rather than written unreadably")

# Through the route and the CLI.
ok = client.post("/ontology-packages", json={"id": "desk", "organization_id": "default", "owning_project_id": "default", "display_name": "Desk"})
check(ok.status_code == 201, "create a package", ok.text[:300])
ok = client.post("/ontology-packages/desk/versions", json={"version": "1.0.0", "manifest": manifest})
check(ok.status_code == 201, "add a version", ok.text[:300])
exported = client.get("/ontology-packages/desk/versions/1.0.0/export/rdf?format=rdfxml").json()
check(exported["media_type"] == "application/rdf+xml" and exported["content"].startswith("<?xml"), "the route serves it", exported.get("media_type"))


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


target = Path(tmpdir.name) / "desk.owl"
with patch("ontology_cli._call", side_effect=through_app):
    ontology_cli.execute(ontology_cli.build_parser().parse_args(["export-rdf", "--package", "desk", "--version", "1.0.0",
                                                                "--output", str(target)]))
check(target.read_text().startswith("<?xml"), "and the CLI writes a .owl file as RDF/XML")

print(f"rdfxml writer: {passed} checks passed")
