"""A list's length crosses SHACL and JSON Schema as a count of values (I41).

PLAN_MIDTERM_2026-12-24 P25. A list property's `min_length` and `max_length` bound how many
values it holds. The SHACL export wrote them as sh:minLength and sh:maxLength, which SHACL
applies to each value's text, so another SHACL tool checked something else; the SHACL import
turned sh:maxCount 5 into "a list" and dropped the 5; the JSON Schema import dropped minItems
and maxItems; and the registry's JSON Schema stated no lengths or patterns at all. A JSON Schema
format other than a date or a date-time was dropped without a note.

  python oms/test_list_lengths.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import ontology_interchange as oi, ontology_registry  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


manifest = {"schema_version": 1, "package_id": "lists", "object_types": [
    {"id": "Basket", "display_name": "Basket", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True, "min_length": 3, "max_length": 12,
                             "pattern": "^[A-Z0-9]+$"},
                    "tickers": {"type": "array", "base_type": "array", "required": True, "min_length": 2, "max_length": 10},
                    "notes": {"type": "array", "base_type": "array", "max_length": 5}}}]}
turtle = oi.export_manifest(manifest, package_id="lists", version="1.0.0", fmt="turtle")
tickers = turtle[turtle.index("sh:path pkg:Basket-tickers"):][:400]
check("sh:minCount 2" in tickers and "sh:maxCount 10" in tickers and "sh:minLength" not in tickers and "sh:maxLength" not in tickers,
      "I41: a list's length is exported as sh:minCount and sh:maxCount, not as text length", tickers)
code = turtle[turtle.index("sh:path pkg:Basket-code"):][:400]
check("sh:minLength 3" in code and "sh:maxLength 12" in code, "a text property keeps sh:minLength and sh:maxLength", code)
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
again = oi.triples_to_manifest(standard, package_id="lists").manifest["object_types"][0]["properties"]
check(again["tickers"].get("min_length") == 2 and again["tickers"].get("max_length") == 10 and again["tickers"]["required"] is True
      and again["notes"].get("max_length") == 5 and not again["notes"].get("required"),
      "a SHACL reader gets the list's counts back as its lengths", {k: again[k] for k in ("tickers", "notes")})

check(not again["notes"].get("required"), "an optional list does not come back required", again["notes"])
optional_least = {**manifest, "object_types": [{**manifest["object_types"][0], "properties": {
    **manifest["object_types"][0]["properties"], "notes": {"type": "array", "base_type": "array", "min_length": 2}}}]}
plain = [t for t in oi.parse_turtle(oi.export_manifest(optional_least, package_id="lists", version="1.0.0", fmt="turtle"))
         if not t[1].value.startswith(oi.OP)]
check(not oi.triples_to_manifest(plain, package_id="lists").manifest["object_types"][0]["properties"]["notes"].get("required"),
      "nor does an optional list with a least length, which SHACL's minCount would make required")
owl_side = turtle[turtle.index("pkg:Basket-tickers\n"):][:600]
check("xsd:minLength" not in owl_side and "xsd:maxLength" not in owl_side,
      "the OWL data range leaves a list's lengths out, since its facets would bound each value's text", owl_side)
schema = ontology_registry._json_property(manifest["object_types"][0]["properties"]["tickers"])
check(schema.get("minItems") == 2 and schema.get("maxItems") == 10 and "minLength" not in schema,
      "the registry's JSON Schema states minItems and maxItems for a list", schema)
schema = ontology_registry._json_property(manifest["object_types"][0]["properties"]["code"])
check(schema.get("minLength") == 3 and schema.get("maxLength") == 12 and schema.get("pattern") == "^[A-Z0-9]+$",
      "and minLength, maxLength and pattern for text", schema)
flagged = ontology_registry._json_property({"base_type": "string", "pattern": "^a", "pattern_flags": "i"})
check("pattern" not in flagged, "a flagged pattern, which JSON Schema cannot state, is left out", flagged)

document = {"$defs": {"Basket": {"type": "object", "required": ["code"], "properties": {
    "code": {"type": "string"},
    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 10, "uniqueItems": True},
    "contact": {"type": "string", "format": "email"},
    "opened": {"type": "string", "format": "date"}}}}, "$ref": "#/$defs/Basket"}
result = oi.import_text(json.dumps(document), "jsonschema", package_id="lists")
props = result.manifest["object_types"][0]["properties"]
notes = result.report["notes"]
check(props["tickers"].get("min_length") == 2 and props["tickers"].get("max_length") == 10,
      "the JSON Schema import reads minItems and maxItems", props["tickers"])
check(not any("minItems" in note["message"] or "maxItems" in note["message"] for note in notes)
      and any("uniqueItems" in note["message"] for note in notes), "and reports only what it still drops", notes)
check(any(note["code"] == "FORMAT_NOT_CARRIED" and note["subject"].endswith("contact") for note in notes)
      and not any(note["code"] == "FORMAT_NOT_CARRIED" and note["subject"].endswith("opened") for note in notes),
      "a format it does not check is reported; a date is not, since it is read as a date", notes)

print(f"list lengths: {passed} checks passed")
