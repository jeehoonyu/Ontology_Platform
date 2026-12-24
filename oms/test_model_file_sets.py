"""A modular ontology is imported as one model from several files (I50).

PLAN_MIDTERM_2026-12-24 P34. FIBO's foundations (FND) are 59 RDF/XML modules that owl:import one
another; a class in one module is the domain of a property in another. One file at a time, each
module arrived with its links missing and its imports reported as not followed. The import
route now takes `files`, the CLI's `--input` takes several files or a folder, and the set is read
as one model: each file's blank nodes kept apart, shared statements counted once, and an
owl:imports of a module in the set followed. The 59 FND modules read this way give 453 types
and 182 links in a quarter of a second.

  python oms/test_model_file_sets.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'file_sets.db')}"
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


PREFIXES = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix a: <https://example.org/onto/Agents/> .
@prefix o: <https://example.org/onto/Organizations/> .
"""
AGENTS = PREFIXES + """<https://example.org/onto/Agents/> a owl:Ontology .
a:Agent a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty a:hasName ; owl:cardinality 1 ] .
a:hasName a owl:DatatypeProperty ; rdfs:domain a:Agent ; rdfs:range xsd:string .
"""
ORGANIZATIONS = PREFIXES + """<https://example.org/onto/Organizations/> a owl:Ontology ;
    owl:imports <https://example.org/onto/Agents/>, <https://example.org/onto/Elsewhere/> .
o:Organization a owl:Class ; rdfs:subClassOf a:Agent ,
    [ a owl:Restriction ; owl:onProperty o:employs ; owl:minCardinality 1 ] .
o:employs a owl:ObjectProperty ; rdfs:domain o:Organization ; rdfs:range a:Agent .
a:hasName a owl:DatatypeProperty ; rdfs:domain a:Agent ; rdfs:range xsd:string .
"""

alone = oi.import_text(ORGANIZATIONS, "turtle", package_id="orgs")
check(not alone.manifest["link_types"], "one module alone has no link, since its range is in another file", alone.manifest["link_types"])

result = oi.import_texts([(AGENTS, "turtle"), (ORGANIZATIONS, "turtle")], package_id="orgs")
types = {item["id"]: item for item in result.manifest["object_types"]}
check({"Agent", "Organization"} <= set(types), "I50: the classes of both modules arrive", sorted(types))
check(types["Agent"]["properties"]["hasName"]["required"] and "hasName" in types["Organization"]["properties"],
      "each file's restriction is read on its own blank node and a subclass inherits across files", types["Organization"]["properties"])
links = [(link["source_object_type_id"], link["target_object_type_id"]) for link in result.manifest["link_types"]]
check(links == [("Organization", "Agent")], "a property in one module links to a class in another", links)
codes = [(note["code"], note["subject"]) for note in result.report["notes"] if note["code"] in ("IMPORT_NOT_FOLLOWED", "MULTIPLE_DOMAINS")]
check(codes == [("IMPORT_NOT_FOLLOWED", "https://example.org/onto/Elsewhere/")],
      "an import of a module in the set is followed, one outside it reported once, and a statement two files share counted once", codes)
check(result.report["files"] == 2, "the report counts the files", result.report)

for files, phrase in (([], "No file"), ([(AGENTS, "turtle")] * (oi.MAX_FILES + 1), "At most"),
                      ([(AGENTS, "turtle"), ("{}", "jsonschema")], "one at a time"),
                      ([(AGENTS, "turtle"), ("@prefix broken", "turtle")], "File 2")):
    try:
        oi.import_texts(files, package_id="orgs")
        check(False, f"refused: {phrase}")
    except oi.InterchangeError as exc:
        check(phrase in str(exc), f"refused: {phrase}", str(exc))

# Through the route and the CLI, with a folder standing for its files.
assert client.post("/ontology-packages", json={"id": "orgs", "organization_id": "default", "owning_project_id": "default",
                                                "display_name": "orgs"}).status_code in (200, 201)
both = client.post("/ontology-packages/orgs/versions/import-rdf", json={"version": "1.0.0", "content": AGENTS, "format": "turtle",
                                                                         "files": [{"format": "turtle", "content": AGENTS}]})
check(both.status_code == 422, "the route takes content or files, not both", both.text[:200])
folder = Path(tmpdir.name) / "modules"
(folder / "nested").mkdir(parents=True)
(folder / "Agents.ttl").write_text(AGENTS)
(folder / "nested" / "Organizations.ttl").write_text(ORGANIZATIONS)
(folder / "README.md").write_text("not a model")
(folder / "catalog-v001.xml").write_text('<?xml version="1.0"?><catalog prefer="public" xmlns="urn:oasis:names:tc:entity:xmlns:xml:catalog"/>')


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


with patch("ontology_cli._call", side_effect=through_app):
    imported = ontology_cli.execute(ontology_cli.build_parser().parse_args(
        ["import-rdf", "--package", "orgs", "--version", "1.0.0", "--input", str(folder)]))
check(imported["validation"] == "PASS" and imported["import_report"]["files"] == 2,
      "the CLI reads every model file under a folder, not Protégé's XML catalog, and imports them as one version", imported["import_report"].get("files"))
stored = client.get("/ontology-packages/orgs/versions/1.0.0/export").json()["version"]["manifest"]
check(len(stored["link_types"]) == 1 and len(stored["object_types"]) == 2, "the version holds the whole model", stored["link_types"])

# The import routes refuse a body past their ceiling before reading it.
from app import body_limits  # noqa: E402

check(body_limits.limit_for("/ontology-packages/orgs/versions/import-rdf") == 2 * oi.MAX_SET_BYTES + 65536
      and body_limits.limit_for("/ontology-packages/orgs/versions") == 0, "only the import routes have a ceiling")
with patch.object(body_limits, "_LIMITS", [(body_limits._LIMITS[0][0], 1000)]):
    large = client.post("/ontology-packages/orgs/versions/import-rdf", json={"version": "9.0.0", "format": "turtle", "content": AGENTS * 5})
    check(large.status_code == 413, "a body past the ceiling is refused with 413", large.text[:200])
    small = client.post("/ontology-packages/orgs/versions/import-rdf", content=b'{"version": "9.0.0"}',
                        headers={"content-type": "application/json"})
    check(small.status_code == 422, "a body under it reaches the route", small.status_code)

print(f"model file sets: {passed} checks passed")
