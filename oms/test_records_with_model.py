"""Data whose model is in other files becomes records and links (I57).

PLAN_MIDTERM_2026-12-24 P41. A product page's data names schema.org's terms but carries no
model, so every reference between its objects was kept only as a value (LINK_NOT_IN_MODEL), and
the model's links were never used. The records route now takes the model's files beside the
data (`model`), the CLI `rdf-records --model <files or folder>`, and references become link
rows of the model's link types, through a superclass's link where the model has one. The model's
own individuals do not become records, and schema.org's http and https names are one name
(its context says http, its current release https). 2,000 product pages against the full
schema.org release take about half a second.

  python oms/test_records_with_model.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'records_model.db')}"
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


# A model shaped as schema.org's release writes it (https), with an individual of its own.
MODEL = """@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix schema: <https://schema.org/> .
schema:Text a rdfs:Class, schema:DataType .
schema:Thing a rdfs:Class .
schema:Organization a rdfs:Class ; rdfs:subClassOf schema:Thing .
schema:Corporation a rdfs:Class ; rdfs:subClassOf schema:Organization .
schema:Product a rdfs:Class ; rdfs:subClassOf schema:Thing .
schema:Offer a rdfs:Class ; rdfs:subClassOf schema:Thing .
schema:name a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ; schema:domainIncludes schema:Thing ; schema:rangeIncludes schema:Text .
schema:offers a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ; schema:domainIncludes schema:Product ; schema:rangeIncludes schema:Offer .
schema:seller a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ; schema:domainIncludes schema:Offer ; schema:rangeIncludes schema:Organization .
schema:InStock a schema:Offer .
"""
PAGE = [{"@context": "https://schema.org", "@type": "Product", "@id": "https://shop.example/p/42", "name": "Kettle",
         "offers": {"@type": "Offer", "price": "29.99", "seller": {"@type": "Corporation", "name": "Shop Inc"}}}]
data = oi.parse_jsonld(json.dumps(PAGE))
alone = oi.triples_to_records(data)
check(not alone["links"] and any(note["code"] == "LINK_NOT_IN_MODEL" for note in alone["notes"]),
      "without its model, references stay values", alone["notes"])
result = oi.triples_to_records(data, model=oi.parse_turtle(MODEL))
check(result["links"] == {"offers": [{"source_id": "42", "target_id": "42.offers"}],
                          "seller": [{"source_id": "42.offers", "target_id": "42.offers.seller"}]},
      "I57: with it, references become link rows, across http and https, and through a superclass's link", result["links"])
check(set(result["records"]) == {"Product", "Offer", "Corporation"} and not result["notes"],
      "the model's own individual is not a record", result["records"])

folder = Path(tmpdir.name) / "schema"
folder.mkdir()
(folder / "schema.ttl").write_text(MODEL)
page = Path(tmpdir.name) / "page.jsonld"
page.write_text(json.dumps(PAGE))


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


with patch("ontology_cli._call", side_effect=through_app):
    written = ontology_cli.execute(ontology_cli.build_parser().parse_args(
        ["rdf-records", "--input", str(page), "--output-dir", str(Path(tmpdir.name) / "out"), "--id-prefix", "web:", "--model", str(folder)]))
check(written["link_counts"] == {"offers": 1, "seller": 1} and written["counts"] == {"Product": 1, "Offer": 1, "Corporation": 1},
      "the route and the CLI take the model as a folder", written)
rows = json.loads((Path(tmpdir.name) / "out" / "seller.links.json").read_text())
check(rows == [{"source_id": "web:42.offers", "target_id": "web:42.offers.seller"}], "with the id prefix on both ends", rows)

# Review fixes: data and model written under https://schema.org/, in one file, still meet.
HTTPS = MODEL + """<https://shop.example/p/7> a schema:Product ; schema:offers <https://shop.example/o/7> .
<https://shop.example/o/7> a schema:Offer ; schema:seller <https://shop.example/c/1> .
<https://shop.example/c/1> a schema:Corporation .
"""
in_file = oi.triples_to_records(oi.parse_turtle(HTTPS))
check(sorted(in_file["records"]) == ["Corporation", "Offer", "Product"] and in_file["link_counts"] == {"offers": 1, "seller": 1},
      "https data with its model in the same file keeps its class names and links", in_file)

print(f"records with model: {passed} checks passed")
