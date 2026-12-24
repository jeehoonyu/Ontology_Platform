"""A project's objects under an installed package go back out as RDF (I59).

PLAN_MIDTERM_2026-12-24 P43. Data came in from RDF (rdf-records, load-records) but could not go
back out: another RDF tool, or another platform, saw the model and none of the objects.
`GET /ontology-package-installations/{id}/export/rdf` writes one page of the installation's
objects as individuals of the package's classes, each value with its datatype under the
property IRI the model's export uses (the declaring class's, since I52), and each link as a
statement of its property. Read back with the model, the records are the ones that were loaded.

  python oms/test_object_export.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_export.db')}"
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
@prefix ex: <https://example.org/trade#> .
ex:Party a owl:Class . ex:Desk a owl:Class ; rdfs:subClassOf ex:Party .
ex:Trade a owl:Class .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Party ; rdfs:range xsd:string .
ex:tradeDate a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:date .
ex:quantity a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:integer .
ex:price a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:decimal .
ex:settled a owl:DatatypeProperty ; rdfs:domain ex:Trade ; rdfs:range xsd:boolean .
ex:bookedBy a owl:ObjectProperty , owl:FunctionalProperty ; rdfs:domain ex:Trade ; rdfs:range ex:Desk .
"""
DATA = """@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/trade#> .
ex:rates a ex:Desk ; ex:name "Rates desk" .
ex:t1 a ex:Trade ; ex:tradeDate "2026-12-24"^^xsd:date ; ex:quantity 100 ; ex:price 101.25 ; ex:settled true ; ex:bookedBy ex:rates .
ex:t2 a ex:Trade ; ex:tradeDate "2026-12-23"^^xsd:date ; ex:quantity 7 ; ex:price 99.5 ; ex:settled false ; ex:bookedBy ex:rates .
"""
folder = Path(tmpdir.name)
(folder / "model.ttl").write_text(MODEL)
(folder / "data.ttl").write_text(DATA)
cli("add-model", "--input", str(folder / "model.ttl"), "--package", "trades", "--version", "1.0.0", "--project", "default", "--namespace", "tr")
loaded = cli("rdf-records", "--input", str(folder / "data.ttl"), "--model", str(folder / "model.ttl"),
             "--output-dir", str(folder / "records"), "--id-prefix", "desk1:")
check(loaded["link_counts"] == {"bookedBy": 2}, "the data's link rows", loaded)
result = cli("load-records", "--records-dir", str(folder / "records"), "--project", "default", "--namespace", "tr")
check(result["failed"] == 0, "the records load", result)
installation_id = client.get("/ontology-package-installations", params={"project_id": "default"}).json()[0]["id"]

exported = client.get(f"/ontology-package-installations/{installation_id}/export/rdf").json()
check(exported["objects"] == 3 and exported["links"] == 2 and exported["next_after"] is None, "I59: the objects and links go out", exported)
model_turtle = client.get("/ontology-packages/trades/versions/1.0.0/export/rdf").json()["content"]
back = oi.triples_to_records(oi.parse_turtle(exported["content"]), model=oi.parse_turtle(model_turtle))
trades = {row["id"]: row for row in back["records"]["Trade"]}
check(trades["desk1:t1"]["tradeDate"] == "2026-12-24" and trades["desk1:t1"]["quantity"] == 100 and trades["desk1:t1"]["settled"] is True
      and trades["desk1:t2"]["price"] == 99.5, "read back with the model, each value keeps its datatype and its object its id", trades)
check(all(set(row) <= {"id", "_iri", "tradeDate", "quantity", "price", "settled", "bookedBy"} for row in trades.values()),
      "I65: the id the export writes as a property is read back as the record's id, not as id_2", trades)
check(back["records"]["Desk"][0]["name"] == "Rates desk", "a property declared on a superclass is read back under its own name",
      back["records"]["Desk"])
check(back["links"] == {"bookedBy": [{"source_id": "desk1:t1", "target_id": "desk1:rates"}, {"source_id": "desk1:t2", "target_id": "desk1:rates"}]},
      "and the links land on the same link type", back["links"])
for fmt in ("jsonld", "rdfxml"):
    text = client.get(f"/ontology-package-installations/{installation_id}/export/rdf", params={"format": fmt}).json()["content"]
    check(oi.triples_to_records(oi.parse(text, fmt), model=oi.parse_turtle(model_turtle))["records"] == back["records"], f"{fmt} as well")

first = client.get(f"/ontology-package-installations/{installation_id}/export/rdf", params={"limit": 2}).json()
rest = client.get(f"/ontology-package-installations/{installation_id}/export/rdf", params={"limit": 2, "after": first["next_after"]}).json()
check(first["objects"] == 2 and first["next_after"] and rest["objects"] == 1 and rest["next_after"] is None,
      "pages follow in id order", (first["next_after"], rest["objects"]))
check(client.get("/ontology-package-installations/nowhere/export/rdf").status_code == 404, "an unknown installation is not found")

# I60: add-data does rdf-records and load-records in one step; a reload updates, not duplicates.
again = cli("add-data", "--input", str(folder / "data.ttl"), "--model", str(folder / "model.ttl"),
            "--project", "default", "--namespace", "tr", "--id-prefix", "desk1:")
check(again["failed"] == 0 and again["counts"] == {"Desk": 1, "Trade": 2} and sum(item["objects_created"] for item in again["loaded"]) == 0
      and sum(item["links_created"] for item in again["loaded"]) == 0, "add-data loads in one step, and a reload creates nothing twice", again)
check(client.get(f"/ontology-package-installations/{installation_id}/export/rdf").json()["objects"] == 3, "still three objects")

# Review fixes: ids that need escaping come back as they were, a list of one stays a list, a value
# its type does not allow is written as text, and a value RDF/XML cannot carry is a 422.
records = oi.export_objects({"object_types": [{"id": "T", "properties": {"tags": {"base_type": "array"}, "n": {"base_type": "integer"},
                                                                         "d": {"base_type": "decimal"}}}]},
                            package_id="p", version="1", namespace="ns",
                            objects=[("a b#c", "ns__T", {"tags": ["only"], "n": "seven", "d": 1e-07})], links=[], fmt="turtle")
row = oi.triples_to_records(oi.parse_turtle(records))["records"]["T"][0]
check(row["id"] == "a b#c" and row["tags"] == ["only"] and row["n"] == "seven" and row["d"] == 1e-07, "awkward values survive", row)
try:
    oi.export_objects({"object_types": [{"id": "T", "properties": {"s": {"base_type": "string"}}}]}, package_id="p", version="1",
                      namespace="ns", objects=[("x", "ns__T", {"s": "a\x01b"})], links=[], fmt="rdfxml")
    check(False, "a control character in RDF/XML is refused")
except oi.InterchangeError:
    check(True, "a control character in RDF/XML is refused")

from app import production_auth  # noqa: E402

viewer = production_auth.Principal("vic", "Vic", "vic@example.test", ["viewer"], ["view"], organization_id="default", project_ids=["default"])
app.dependency_overrides[production_auth.current_principal] = lambda: viewer
check(client.get(f"/ontology-package-installations/{installation_id}/export/rdf").status_code == 403,
      "it needs the export permission", None)
# A sensitive property's values are left out for a caller who may export but not see them.
from sqlalchemy.orm.attributes import flag_modified  # noqa: E402

from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402

with SessionLocal() as db:
    trade = db.query(models.ObjectType).filter(models.ObjectType.id == "tr__Trade").one()
    trade.properties = {**trade.properties, "price": {**trade.properties["price"], "sensitive": True}}
    flag_modified(trade, "properties")
    db.commit()
exporter = production_auth.Principal("eve", "Eve", "eve@example.test", ["analyst"], ["view", "export"],
                                     organization_id="default", project_ids=["default"])
app.dependency_overrides[production_auth.current_principal] = lambda: exporter
masked = client.get(f"/ontology-package-installations/{installation_id}/export/rdf")
check(masked.status_code == 200 and "Trade-price" not in masked.json()["content"] and "Trade-quantity" in masked.json()["content"],
      "a sensitive property is left out for a caller without view_sensitive", masked.text[:300])
app.dependency_overrides.clear()
check("Trade-price" in client.get(f"/ontology-package-installations/{installation_id}/export/rdf").json()["content"],
      "and kept for one who may see it")

print(f"object export: {passed} checks passed")
