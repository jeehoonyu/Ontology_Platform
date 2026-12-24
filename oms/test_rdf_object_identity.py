"""An object loaded from RDF keeps the IRI it came from (decision D8 of PLAN_MIDTERM_2026-12-24).

A record's id is its IRI's last segment after the id prefix, so two IRIs can give one id: SOSA's
examples name a well drilling `.../WellDrilling/4578` and a sensor platform `.../DHT22/4578`.
Within one file they are numbered apart (ID_COLLISION); across files or loads they were not,
and a second object of the same type silently overwrote the first. The id stays as it was; the
IRI is kept in the object's lineage, a later record from another IRI is refused and the error
names both, and the same IRI loaded again updates as before.

  python oms/test_rdf_object_identity.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'rdf_object_identity.db')}"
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


MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/sense#> .
ex:Platform a owl:Class . ex:Sensor a owl:Class .
ex:label a owl:DatatypeProperty ; rdfs:domain ex:Platform ; rdfs:range xsd:string .
"""
FIRST = """@prefix ex: <https://example.org/sense#> .
<https://example.org/WellDrilling/4578> a ex:Platform ; ex:label "Well drilling" .
<https://example.org/DHT22/9> a ex:Sensor ; ex:label "Kitchen" .
"""
SECOND = """@prefix ex: <https://example.org/sense#> .
<https://example.org/Rig/4578> a ex:Platform ; ex:label "Another rig" .
"""
THIRD = """@prefix ex: <https://example.org/sense#> .
<https://example.org/Sensors/9> a ex:Platform ; ex:label "A platform with a sensor's id" .
"""
folder = Path(tmpdir.name)
for name, text in (("model.ttl", MODEL), ("first.ttl", FIRST), ("second.ttl", SECOND), ("third.ttl", THIRD)):
    (folder / name).write_text(text)
cli("add-model", "--input", str(folder / "model.ttl"), "--package", "sense", "--version", "1.0.0", "--project", "default", "--namespace", "se")


def load(name):
    return cli("add-data", "--input", str(folder / name), "--model", str(folder / "model.ttl"),
               "--project", "default", "--namespace", "se", "--id-prefix", "s:")


first = load("first.ttl")
check(first["failed"] == 0, "the first file loads", first)
platform = client.get("/objects/se__Platform/s:4578").json()
check((platform.get("lineage") or {}).get("iri") == "https://example.org/WellDrilling/4578", "D8: the object keeps its IRI", platform)

second = load("second.ttl")
refused = [item for item in second["loaded"] if item["status"] != "SUCCESS"]
check(len(refused) == 1 and "https://example.org/WellDrilling/4578" in str(refused[0]["error"])
      and "https://example.org/Rig/4578" in str(refused[0]["error"]), "a record from another IRI is refused, naming both", second)
unchanged = client.get("/objects/se__Platform/s:4578").json()["properties"]
check("Well drilling" in unchanged.values() and "Another rig" not in unchanged.values(), "and the first object is unchanged", unchanged)

third = load("third.ttl")
error = str([item["error"] for item in third["loaded"] if item["status"] != "SUCCESS"])
check("another object type" in error and "https://example.org/DHT22/9" in error and "https://example.org/Sensors/9" in error,
      "an id held by another type names both IRIs too", third)

again = load("first.ttl")
check(again["failed"] == 0 and sum(item["objects_created"] for item in again["loaded"]) == 0, "the same IRI loaded again updates", again)

print(f"test_rdf_object_identity: {passed} checks passed")
