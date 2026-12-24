"""An installed vocabulary's empty types do not sink the health score (I61).

PLAN_MIDTERM_2026-12-24 P44, found after loading 5,000 product pages into schema.org. Each of
the 907 types schema.org installs had three warnings of its own when it held no objects (no
objects, no object view, no policy), so a project of 15,000 sound objects and 10,000 links
scored 0 of 100. A type a package installed that holds no objects is now counted in one note
(PACKAGE_TYPES_UNUSED, INFO); a type the project uses, and any type the project made itself,
is checked as before.

  python oms/test_health_package_types.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'health_package_types.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:400]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


classes = "\n".join(f"ex:Unused{n} a owl:Class ; rdfs:comment \"Kept for later\" ." for n in range(40))
MODEL = f"""@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/vocab#> .
ex:Product a owl:Class ; rdfs:comment "A thing for sale" .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Product ; rdfs:range xsd:string .
{classes}
"""
folder = Path(tmpdir.name)
(folder / "vocab.ttl").write_text(MODEL)
(folder / "data.ttl").write_text("@prefix ex: <https://example.org/vocab#> .\nex:kettle a ex:Product ; ex:name \"Kettle\" .\n")
cli("add-model", "--input", str(folder / "vocab.ttl"), "--package", "vocab", "--version", "1.0.0", "--project", "default", "--namespace", "v")
cli("add-data", "--input", str(folder / "data.ttl"), "--project", "default", "--namespace", "v")
assert client.post("/object-types", json={"id": "Own", "project_id": "default", "display_name": "Own", "properties": {}}).status_code in (200, 201)

run = client.post("/ontology/health/run", json={"project_id": "default"}).json()
codes = [(item["code"], item["resource_id"]) for item in run["findings"]]
unused = [item for item in run["findings"] if item["code"] == "PACKAGE_TYPES_UNUSED"]
check(len(unused) == 1 and unused[0]["severity"] == "INFO" and unused[0]["count"] == 40,
      "I61: the forty empty installed types are one note", unused)
check(not any(code in ("NO_RUNTIME_OBJECTS", "MISSING_OBJECT_VIEW", "MISSING_POLICY_COVERAGE") and resource.startswith("v__Unused")
              for code, resource in codes), "and have no warnings of their own", codes[:10])
check(("MISSING_OBJECT_VIEW", "v__Product") in codes and ("NO_RUNTIME_OBJECTS", "Own") in codes,
      "a type the project uses, and one it made itself, are checked as before", codes)

print(f"health package types: {passed} checks passed")
