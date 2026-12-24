"""A SKOS code list imports as an object type with its concepts as rows (I34).

PLAN_MIDTERM_2026-12-24 P18. Code lists (currencies, countries, industry classifications) are
published in SKOS as often as in OWL: a skos:ConceptScheme of skos:Concepts. Nothing in such a
file is an owl:Class, so an import made nothing of it. Each scheme now becomes an object type
keyed by the concept's local name, with the SKOS facts its concepts use (preferred label,
notation, alternative labels, definition, broader concepts) as properties, and with
`--individuals` the concepts install as that type's reference data.

  python oms/test_skos_schemes.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'skos.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import models, ontology_interchange as oi  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


CODES = """@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix ex: <https://example.org/sectors#> .
ex:sectors a skos:ConceptScheme ; skos:prefLabel "Sectors"@en, "Sektoren"@de ; skos:hasTopConcept ex:energy .
ex:energy a skos:Concept ; skos:prefLabel "Energie"@de, "Energy"@en ; skos:notation "10" .
ex:oil a skos:Concept ; skos:inScheme ex:sectors ; skos:prefLabel "Oil, gas and coal"@en ; skos:notation "1010" ;
  skos:altLabel "Fossil fuels"@en ; skos:definition "Companies that explore for or produce fossil fuels."@en ; skos:broader ex:energy .
ex:solar a skos:Concept ; skos:topConceptOf ex:sectors ; skos:prefLabel "Solar"@en .
ex:orphan a skos:Concept ; skos:prefLabel "In no scheme"@en .
"""

schema_only = oi.import_text(CODES, "turtle", package_id="sectors")
types = schema_only.manifest["object_types"]
check(len(types) == 1 and types[0]["id"] == "sectors" and types[0]["display_name"] == "Sectors",
      "I34: the scheme becomes one object type, named by its English label", types)
sector = types[0]
check(sector["primary_key"] == "id" and sector["title_key"] == "prefLabel"
      and set(sector["properties"]) == {"id", "prefLabel", "notation", "altLabels", "definition", "broader"},
      "keyed by the concept's local name, with the SKOS facts its concepts use", sector)
codes = {note["code"] for note in schema_only.report["notes"]}
check("SKOS_SCHEME_READ" in codes and "CONCEPTS_WITHOUT_SCHEME" in codes and "reference_data" not in schema_only.manifest,
      "without individuals it says the concepts were not carried, and that one names no scheme", schema_only.report["notes"])

full = oi.import_text(CODES, "turtle", package_id="sectors", individuals=True)
rows = {row["id"]: row for row in full.manifest["reference_data"][0]["rows"]}
check(set(rows) == {"energy", "oil", "solar"}, "a concept joins its scheme by inScheme, topConceptOf or hasTopConcept", sorted(rows))
check(rows["energy"]["prefLabel"] == "Energy" and rows["oil"]["broader"] == ["energy"]
      and rows["oil"]["altLabels"] == ["Fossil fuels"] and rows["oil"]["notation"] == "1010",
      "each row carries its label, notation, alternative labels and broader concepts", rows["oil"])
check(not any(note["code"] in ("INDIVIDUALS_NOT_CARRIED", "INDIVIDUAL_LINKS_NOT_CARRIED") for note in full.report["notes"]),
      "and nothing SKOS carries is reported dropped", full.report["notes"])

# Through the app, with the one command a second project uses.
codes_file = Path(tmpdir.name) / "sectors.ttl"
codes_file.write_text(CODES)


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


with patch("ontology_cli._call", side_effect=through_app):
    added = ontology_cli.execute(ontology_cli.build_parser().parse_args([
        "add-model", "--input", str(codes_file), "--package", "sectors", "--version", "1.0.0",
        "--project", "default", "--namespace", "gics", "--individuals"]))
check("failed" not in added, "the code list validates, publishes and installs", added)
with SessionLocal() as db:
    oil = db.get(models.ObjectInstance, "gics__sectors.oil")
    check(oil is not None and oil.properties.get("prefLabel") == "Oil, gas and coal", "and its concepts are objects of the installed type",
          getattr(oil, "properties", None))

# A file that is not only SKOS keeps its OWL reading.
mixed = CODES + """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
ex:Company a owl:Class .
ex:sector a owl:ObjectProperty ; rdfs:domain ex:Company ; rdfs:range skos:Concept .
"""
both = oi.import_text(mixed, "turtle", package_id="mixed").manifest
check({item["id"] for item in both["object_types"]} == {"Company", "sectors"}, "OWL classes and SKOS schemes import side by side",
      [item["id"] for item in both["object_types"]])

# Time that grows with the list: concepts joined by the scheme's hasTopConcept were each looked
# up in every scheme's list. Comparisons are counted, as in test_interchange_scaling.
def comparisons(size):
    lines = ["@prefix skos: <http://www.w3.org/2004/02/skos/core#> .", "@prefix ex: <https://example.org/big#> .",
             "ex:s a skos:ConceptScheme ; skos:hasTopConcept " + ", ".join(f"ex:c{i}" for i in range(size)) + " ."]
    lines += [f'ex:c{i} a skos:Concept ; skos:prefLabel "C {i}" .' for i in range(size)]
    triples = oi.parse_turtle("\n".join(lines))
    counted = [0]
    original = oi.IRI.__eq__

    def counting(self, other):
        counted[0] += 1
        return original(self, other)

    oi.IRI.__eq__ = counting
    try:
        oi.triples_to_manifest(triples, package_id="big")
    finally:
        oi.IRI.__eq__ = original
    return counted[0] + 1


small, large = comparisons(500), comparisons(1000)
check(large < 3 * small, "reading twice the concepts takes less than three times the comparisons", (small, large))

print(f"skos schemes: {passed} checks passed")
