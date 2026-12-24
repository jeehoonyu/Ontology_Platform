"""A pattern's flags mean the same at every place a pattern is read (I28).

PLAN_MIDTERM_2026-12-24 P13. SHACL's `sh:flags` adds XPath regular-expression flags to
`sh:pattern`. An import reported them and dropped them, so a case-insensitive ticker rule
became case-sensitive. A property now keeps `pattern_flags` (i, m, s, q); `x`, whose meaning
differs here, leaves the pattern out with a note rather than enforce it differently.

  python oms/test_pattern_flags.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pattern_flags.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_interchange as oi, ontology_package_diff as pd, pattern_rules  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


# --- 1. The flags ---------------------------------------------------------------------------------

check(pattern_rules.compile_pattern("^[A-Z]+$", "i").search("aapl"), "i ignores case")
check(pattern_rules.compile_pattern("^b", "m").search("a\nb"), "m lets ^ match after a newline")
check(pattern_rules.compile_pattern("a.b", "s").search("a\nb"), "s lets . match a newline")
check(pattern_rules.compile_pattern("a.b", "q").search("a.b") and not pattern_rules.compile_pattern("a.b", "q").search("axb"),
      "q matches the pattern as literal text")
for bad in ("x", "g", "iz"):
    try:
        pattern_rules.compile_pattern("a", bad)
        check(False, f"{bad!r} is refused")
    except ValueError:
        check(True, f"{bad!r} is refused")

# --- 2. Declared, enforced on write and by the health run -------------------------------------------

ok(client.post("/object-types", json={"id": "listing", "project_id": "default", "display_name": "Listing",
                                      "properties": {"code": {"type": "string"}}}), "create a type")
ok(client.post("/ontology/object-types/listing/properties", json={"name": "ticker", "base_type": "string",
                                                                  "pattern": "^[A-Z]+$", "pattern_flags": "i"}), "I28: declare a flagged pattern")
for flags, body in (("x", {"pattern": "^a$", "pattern_flags": "x"}), ("no pattern", {"pattern_flags": "i"})):
    refused = ok(client.post("/ontology/object-types/listing/properties", json={"name": f"bad{len(flags)}", "base_type": "string", **body}),
                 f"flags {flags} are refused", 422)
    check("pattern_flags" in json.dumps(refused), "and the refusal names them", refused)


def write(object_id, ticker, expect):
    return ok(client.post("/objects", json={"id": object_id, "project_id": "default", "object_type_id": "listing",
                                            "properties": {"code": object_id, "ticker": ticker}}), f"write {ticker}", expect)


write("l1", "aapl", 200)
write("l2", "AAPL", 200)
write("l3", "aapl1", 422)
with SessionLocal() as db:
    db.add(models.ObjectInstance(id="l4", project_id="default", object_type_id="listing",
                                 properties={"code": "l4", "ticker": "br-k"}, created_at=0, updated_at=0))
    db.commit()
run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "listing"}), "run the health check")
finding = next(item for item in run["findings"] if item["code"] == "VALUE_RULE_VIOLATION")
check(finding["count"] == 1 and "ticker (pattern): 1" in finding["detail"],
      "the health run counts only the value the flagged pattern refuses", finding)

# --- 3. Exports, imports, packages and the diff --------------------------------------------------------

manifest = {"schema_version": 1, "package_id": "listings", "object_types": [
    {"id": "Listing", "display_name": "Listing", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True},
                    "ticker": {"type": "string", "base_type": "string", "pattern": "^[A-Z]+$", "pattern_flags": "i"}}}]}
turtle = oi.export_manifest(manifest, package_id="listings", version="1.0.0", fmt="turtle")
check('sh:flags "i"' in turtle, "the SHACL export states the flags", turtle)
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
read_back = oi.triples_to_manifest(standard, package_id="listings").manifest["object_types"][0]["properties"]["ticker"]
check(read_back.get("pattern") == "^[A-Z]+$" and read_back.get("pattern_flags") == "i", "and the standard triples carry them back", read_back)
verbose = turtle.replace('sh:flags "i"', 'sh:flags "x"')
result = oi.triples_to_manifest([t for t in oi.parse_turtle(verbose) if not t[1].value.startswith(oi.OP)], package_id="listings")
check("pattern" not in result.manifest["object_types"][0]["properties"]["ticker"]
      and "PATTERN_FLAGS" in {note["code"] for note in result.report["notes"]},
      "a flag with no equivalent leaves the pattern out, and says so", result.report["notes"])
ok(client.post("/ontology-packages", json={"id": "listings", "display_name": "Listings", "owning_project_id": "default",
                                           "organization_id": "default"}), "create a package", 201)
bad = json.loads(json.dumps(manifest))
bad["object_types"][0]["properties"]["ticker"]["pattern_flags"] = "ix"
ok(client.post("/ontology-packages/listings/versions", json={"version": "0.1.0", "manifest": bad}), "create a version with a bad flag", 201)
issues = ok(client.post("/ontology-packages/listings/versions/0.1.0/validate"), "validate it")["issues"]
check(any(issue["path"].endswith("pattern_flags") for issue in issues), "package validation refuses the flag", issues)
stricter = json.loads(json.dumps(manifest))
stricter["object_types"][0]["properties"]["ticker"].pop("pattern_flags")
check(pd.diff_manifests(manifest, stricter)["breaking"] is True, "dropping i makes the pattern stricter: breaking")
check(pd.diff_manifests(stricter, manifest)["breaking"] is False, "adding i loosens it: not breaking")

print(f"pattern flags: {passed} checks passed")
