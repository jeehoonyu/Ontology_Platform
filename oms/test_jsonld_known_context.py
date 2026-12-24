"""schema.org structured data, with its usual "@context": "https://schema.org", is read (I53).

PLAN_MIDTERM_2026-12-24 P37. Nearly every web page's structured data is JSON-LD that names
schema.org's context by address. The reader fetches no remote context, so every such document
was refused. schema.org's context is now known without fetching it (its published context sets
"@vocab" to http://schema.org/), under its usual addresses; any other remote context is still
refused, and nothing is fetched.

  python oms/test_jsonld_known_context.py
"""
import json
import socket
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


PAGE = {"@context": "https://schema.org", "@type": "Product", "@id": "https://shop.example/p/42", "name": "Kettle", "sku": "K-42",
        "offers": {"@type": "Offer", "price": "29.99", "priceCurrency": "USD"}}


def refuse_network(*args, **kwargs):
    raise AssertionError("the reader opened a connection")


with patch.object(socket, "create_connection", refuse_network), patch.object(socket.socket, "connect", refuse_network):
    for address in ("https://schema.org", "https://schema.org/", "http://schema.org", "https://schema.org/docs/jsonldcontext.json"):
        triples = oi.parse_jsonld(json.dumps({**PAGE, "@context": address}))
        check((oi.IRI("https://shop.example/p/42"), oi.IRI(oi.RDF_TYPE), oi.IRI("http://schema.org/Product")) in triples,
              f"I53: the context {address} is known, not fetched", triples[:2])
    records = oi.triples_to_records(oi.parse_jsonld(json.dumps(PAGE)))["records"]
    check(records["Product"][0]["name"] == "Kettle" and records["Product"][0]["sku"] == "K-42", "its data becomes records", records)
    mixed = oi.parse_jsonld(json.dumps({**PAGE, "@context": ["https://schema.org", {"ex": "https://example.org/"}], "ex:ref": "x"}))
    check(any(triple[1].value == "https://example.org/ref" for triple in mixed), "beside an inline context too")
    for other in ("https://example.org/context.jsonld", "https://schema.org.evil.example/"):
        try:
            oi.parse_jsonld(json.dumps({**PAGE, "@context": other}))
            check(False, f"{other} is refused")
        except oi.InterchangeError as exc:
            check("not fetched" in str(exc), f"any other remote context is refused: {other}", str(exc))

print(f"jsonld known context: {passed} checks passed")
