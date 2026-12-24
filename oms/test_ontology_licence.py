"""An ontology's licence crosses the import and the export (I44).

PLAN_MIDTERM_2026-12-24 P29. The pitfall scan asks every package for a licence (OOPS! P41), but
the import never read the one an OWL file declares on its owl:Ontology, so a published model
under CC BY 4.0 arrived flagged as unlicensed, and the export wrote the manifest's licence only
inside this platform's op:manifest. Dublin Core's and Creative Commons' licence terms are now
read, and the export states dcterms:license.

  python oms/test_ontology_licence.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi, ontology_pitfalls  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def codes(manifest):
    return {item["code"] for item in ontology_pitfalls.scan(manifest)["pitfalls"]}


MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix dcterms: <http://purl.org/dc/terms/> .
@prefix ex: <https://example.org/market#> .
<https://example.org/market> a owl:Ontology ; dcterms:license <https://creativecommons.org/licenses/by/4.0/> .
ex:Exchange a owl:Class ; rdfs:comment "A trading venue" .
"""
manifest = oi.import_text(MODEL, "turtle", package_id="market").manifest
check(manifest.get("license") == "https://creativecommons.org/licenses/by/4.0/", "I44: the declared licence is read", manifest.get("license"))
check("P41" not in codes(manifest), "so the pitfall scan does not call the package unlicensed", codes(manifest))
check("P41" in codes(oi.import_text(MODEL.replace("dcterms:license", "rdfs:seeAlso"), "turtle", package_id="market").manifest),
      "and a model with none is still flagged")
cc = oi.import_text(MODEL.replace("@prefix dcterms: <http://purl.org/dc/terms/> .", "@prefix cc: <http://creativecommons.org/ns#> .")
                    .replace("dcterms:license", "cc:license"), "turtle", package_id="market").manifest
check(cc.get("license") == "https://creativecommons.org/licenses/by/4.0/", "Creative Commons' term is read too")
text = oi.import_text(MODEL.replace("<https://creativecommons.org/licenses/by/4.0/>", '"Internal use only"'), "turtle",
                      package_id="market").manifest
check(text.get("license") == "Internal use only", "and a licence written as text")

turtle = oi.export_manifest(manifest, package_id="market", version="1.0.0", fmt="turtle")
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
check(any(triple[1].value == oi.DCT + "license" for triple in standard), "the export states dcterms:license")
check(oi.triples_to_manifest(standard, package_id="market").manifest.get("license") == manifest["license"],
      "and a reader of the standard triples alone gets it back")

# Review fix: a licence that is not a writable IRI is written as text, not lost.
odd = dict(manifest, license="https://example.org/licence?a=<b>")
for fmt in ("turtle", "rdfxml", "jsonld"):
    written = oi.export_manifest(odd, package_id="market", version="1.0.0", fmt=fmt)
    check(oi.import_text(written, fmt, package_id="market").manifest["license"] == odd["license"], f"{fmt}: an odd licence is kept")

print(f"ontology licence: {passed} checks passed")
