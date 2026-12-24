"""A package version carries reference data that installs with its types (I24).

PLAN_MIDTERM_2026-12-24 P6. A shared model often needs a few rows every project has, such as
the exchanges a market model knows. `reference_data` puts them in the version: validated at
publish, written through the object write path at install, upgraded row by row, retired when a
later version drops them, and restored by a rollback.

  python oms/test_package_reference_data.py
"""
import copy
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'package_reference_data.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_runtime_v1 import ObjectChangeEvent  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


client = TestClient(app)
ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
dana = production_auth.Principal("dana", "Dana", "dana@example.test", ["administrator"],
                                 ["view", "edit", "execute", "publish", "deploy", "export", "restore", "administer"],
                                 organization_id="acme", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: dana
for project in ("models", "desk"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "acme", "display_name": project}), f"create {project}", 201)
ok(client.post("/ontology-packages", json={"id": "markets", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Markets"}), "create package", 201)

BASE = {"schema_version": 1, "package_id": "markets", "object_types": [
    {"id": "Exchange", "display_name": "Exchange", "description": "A trading venue", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True},
                    "name": {"type": "string", "base_type": "string", "required": True},
                    "opens": {"type": "integer", "base_type": "integer", "required": False}}}],
    "reference_data": [{"object_type_id": "Exchange", "rows": [
        {"code": "XNYS", "name": "New York Stock Exchange", "opens": 930},
        {"code": "XNAS", "name": "Nasdaq", "opens": 930}]}]}


def create(version, manifest, expect=201):
    return ok(client.post("/ontology-packages/markets/versions", json={"version": version, "manifest": manifest}), f"create {version}", expect)


def validate(version):
    return ok(client.post(f"/ontology-packages/markets/versions/{version}/validate"), f"validate {version}")


def messages(version):
    return [issue["message"] for issue in validate(version)["issues"] if issue["severity"] == "ERROR"]


# --- 1. Validation ---------------------------------------------------------------------------------

bad_cases = [
    ("0.0.1", lambda m: m["reference_data"].append({"object_type_id": "Venue", "rows": []}), "is not an object type of this package"),
    ("0.0.2", lambda m: m["object_types"][0].pop("primary_key"), "needs a primary_key"),
    ("0.0.3", lambda m: m["reference_data"][0]["rows"].append({"code": "XNYS", "name": "again"}), "appears twice"),
    ("0.0.4", lambda m: m["reference_data"][0]["rows"].append({"code": "XLON", "name": "London", "city": "London"}), "Properties not on"),
    ("0.0.5", lambda m: m["reference_data"][0]["rows"].append({"name": "no key"}), "no value for the primary key"),
    ("0.0.6", lambda m: m.update(reference_data={"Exchange": []}), "must be an array"),
]
for version, edit, phrase in bad_cases:
    manifest = copy.deepcopy(BASE)
    edit(manifest)
    create(version, manifest)
    found = messages(version)
    check(any(phrase in message for message in found), f"I24: refused: {phrase}", found)
create("0.9.0", BASE)
check(validate("0.9.0")["status"] == "PASS", "the reference data validates")

# --- 2. Install -------------------------------------------------------------------------------------

def publish(version, manifest, **extra):
    create(version, manifest)
    return ok(client.post(f"/ontology-packages/markets/versions/{version}/publish", json=extra), f"publish {version}")


def install(version, expect=201):
    return ok(client.post(f"/ontology-packages/markets/versions/{version}/install",
                          json={"target_project_id": "desk", "namespace": "mkt"}), f"install {version}", expect)


def rows():
    with SessionLocal() as db:
        return {row.id: (dict(row.properties or {}), row.is_active)
                for row in db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == "mkt__Exchange")}


publish("1.0.0", BASE)
first = install("1.0.0")
check(first["impact"]["reference_data"] == {"created": 2, "updated": 0, "unchanged": 0, "retired": 0},
      "I24: installing writes the two rows", first["impact"])
stored = rows()
check(stored == {"mkt__Exchange.XNYS": ({"code": "XNYS", "name": "New York Stock Exchange", "opens": 930}, True),
                 "mkt__Exchange.XNAS": ({"code": "XNAS", "name": "Nasdaq", "opens": 930}, True)},
      "into the installed type, in the target project, named by namespace, type and key", stored)
with SessionLocal() as db:
    row = db.get(models.ObjectInstance, "mkt__Exchange.XNYS")
    check(row.project_id == "desk" and row.lineage.get("package_id") == "markets" and row.lineage.get("version") == "1.0.0",
          "each row records the package and version that wrote it", row.lineage)
    check(db.query(ObjectChangeEvent).filter(ObjectChangeEvent.object_id == "mkt__Exchange.XNYS").count() == 1,
          "with its history")
check(install("1.0.0")["idempotent_replay"] is True and len(rows()) == 2, "installing the same version again writes nothing")

# --- 3. Upgrade, and what a version number must say about it ------------------------------------------

upgrade = copy.deepcopy(BASE)
upgrade["reference_data"][0]["rows"] = [
    {"code": "XNYS", "name": "NYSE", "opens": 930},
    {"code": "XLON", "name": "London Stock Exchange", "opens": 800}]
create("1.1.0", upgrade)
refused = ok(client.post("/ontology-packages/markets/versions/1.1.0/publish", json={}), "a dropped row under 1.x", 409)
check([item["kind"] for item in refused["detail"]["breaking_changes"]] == ["reference_row_removed"],
      "I23/I24: dropping a row is breaking, so 1.1.0 is refused", refused["detail"])
diff = ok(client.get("/ontology-packages/markets/versions/1.0.0/diff/1.1.0"), "diff the reference data")
check(sorted((item["kind"], item["path"]) for item in diff["changes"]) == [
    ("reference_row_added", "reference_data.Exchange.XLON"), ("reference_row_changed", "reference_data.Exchange.XNYS"),
    ("reference_row_removed", "reference_data.Exchange.XNAS")], "the diff names each row", diff["changes"])
publish("2.0.0", upgrade)
second = install("2.0.0")
check(second["impact"]["reference_data"] == {"created": 1, "updated": 1, "unchanged": 0, "retired": 1},
      "I24: an upgrade updates, adds and retires row by row", second["impact"])
stored = rows()
check(stored["mkt__Exchange.XNYS"] == ({"code": "XNYS", "name": "NYSE", "opens": 930}, True), "a changed row is updated", stored)
check(stored["mkt__Exchange.XLON"][1] is True and stored["mkt__Exchange.XNAS"][1] is False,
      "a new row is added and a dropped one retired, not deleted", stored)

# --- 4. Rollback --------------------------------------------------------------------------------------

back = ok(client.post(f"/ontology-package-installations/{second['id']}/rollback"), "roll the upgrade back")
check(back["restored_installation_id"] == first["id"], "the first installation is active again", back)
stored = rows()
check(stored["mkt__Exchange.XNYS"] == ({"code": "XNYS", "name": "New York Stock Exchange", "opens": 930}, True)
      and stored["mkt__Exchange.XNAS"][1] is True and stored["mkt__Exchange.XLON"][1] is False,
      "I24: the rollback restores each row as it was", stored)
again = ok(client.post(f"/ontology-package-installations/{first['id']}/rollback"), "roll the first install back", 409)
check("live objects" in again["detail"]["message"],
      "a type that holds objects is still not removed, reference rows included", again["detail"])
check(rows()["mkt__Exchange.XNYS"][1] is True, "and a refused rollback changes no row")

# --- 5. Export and import ---------------------------------------------------------------------------

from app import ontology_interchange as oi  # noqa: E402

exported = ok(client.get("/ontology-packages/markets/versions/2.0.0/export/rdf?format=turtle"), "export 2.0.0 as Turtle")
check("owl:NamedIndividual" in exported["content"] and "Exchange.XLON" in exported["content"],
      "I24: each reference row is an OWL named individual of its class", exported["content"][-600:])
ok(client.post("/ontology-packages", json={"id": "markets_copy", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Markets copy"}), "create a package for the copy", 201)
copied = ok(client.post("/ontology-packages/markets_copy/versions/import-rdf",
                        json={"version": "2.0.0", "format": "turtle", "content": exported["content"]}), "import the export", 201)
check(copied["manifest"]["reference_data"] == upgrade["reference_data"], "and the import reads the rows back", copied["manifest"])
records = oi.triples_to_records(oi.parse_turtle(exported["content"]))
check(sorted(row["code"] for row in records["records"]["Exchange"]) == ["XLON", "XNYS"],
      "another reader that only knows OWL sees the two rows as instances", records["records"])

# --- 6. A code list published in OWL (I27) ----------------------------------------------------------

CODE_LIST = """
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix fx: <https://example.org/fx#> .
fx:Currency a owl:Class ; rdfs:label "Currency" .
fx:Country a owl:Class .
fx:symbol a owl:DatatypeProperty ; rdfs:domain fx:Currency ; rdfs:range xsd:string .
fx:minorUnits a owl:DatatypeProperty ; rdfs:domain fx:Currency ; rdfs:range xsd:integer .
fx:usedIn a owl:ObjectProperty ; rdfs:domain fx:Currency ; rdfs:range fx:Country .
fx:USD a fx:Currency ; fx:symbol "$" ; fx:minorUnits 2 ; fx:usedIn fx:US ; fx:issuer "Federal Reserve" .
fx:JPY a fx:Currency ; fx:symbol "¥" ; fx:minorUnits 0 .
fx:US a fx:Country .
fx:Coin a owl:Thing .
"""
ok(client.post("/ontology-packages", json={"id": "fx", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "FX"}), "create a package for the code list", 201)
plain = ok(client.post("/ontology-packages/fx/versions/import-rdf", json={"version": "0.1.0", "format": "turtle", "content": CODE_LIST}),
           "import the code list as a model only", 201)
check("reference_data" not in plain["manifest"] and "INDIVIDUALS_SKIPPED" in {n["code"] for n in plain["import_report"]["notes"]},
      "by default the individuals stay out, as before", plain["import_report"]["notes"])
with_rows = ok(client.post("/ontology-packages/fx/versions/import-rdf", json={"version": "0.2.0", "format": "turtle", "content": CODE_LIST,
                                                                            "individuals_as_reference_data": True}),
               "import it with its individuals", 201)
blocks = {block["object_type_id"]: block["rows"] for block in with_rows["manifest"]["reference_data"]}
check(sorted(row["id"] for row in blocks["Currency"]) == ["JPY", "USD"]
      and next(row for row in blocks["Currency"] if row["id"] == "USD") == {"id": "USD", "symbol": "$", "minorUnits": 2},
      "I27: each individual of an imported class becomes a row, keyed and with its declared values", blocks)
codes = {note["code"]: note["message"] for note in with_rows["import_report"]["notes"]}
check("issuer" in codes.get("VALUES_NOT_CARRIED", "") and "INDIVIDUAL_LINKS_NOT_CARRIED" in codes
      and "INDIVIDUALS_NOT_CARRIED" in codes
      and "INDIVIDUALS_SKIPPED" not in codes, "what has no place in a row is reported", codes)
check(ok(client.post("/ontology-packages/fx/versions/0.2.0/validate"), "validate it")["status"] == "PASS", "the rows validate")
ok(client.post("/ontology-packages/fx/versions/0.2.0/publish", json={}), "publish it")
installed = ok(client.post("/ontology-packages/fx/versions/0.2.0/install", json={"target_project_id": "desk", "namespace": "fx"}),
               "install it", 201)
check(blocks["Country"] == [{"id": "US"}] and installed["impact"]["reference_data"]["created"] == 3,
      "and the rows, the country's too, install with the types", installed["impact"]["reference_data"])

# --- 7. Refusals at install ---------------------------------------------------------------------------

with SessionLocal() as db:
    db.add(models.ObjectInstance(id="mkt__Exchange.XTKS", project_id="desk", object_type_id="mkt__Exchange",
                                 properties={"code": "XTKS", "name": "Tokyo"}, created_at=0, updated_at=0))
    db.commit()
taken = copy.deepcopy(upgrade)
taken["reference_data"][0]["rows"].append({"code": "XTKS", "name": "Japan Exchange"})
publish("3.0.0", taken)
conflict = install("3.0.0", expect=409)
check(conflict["detail"]["object_id"] == "mkt__Exchange.XTKS", "a row whose id another writer holds is refused", conflict["detail"])
wrong = copy.deepcopy(BASE)
wrong["reference_data"][0]["rows"].append({"code": "XHKG", "name": "Hong Kong", "opens": "half past nine"})
nullable = copy.deepcopy(BASE)
nullable["reference_data"][0]["rows"][1]["opens"] = None
create("3.9.0", nullable)
check(validate("3.9.0")["status"] == "PASS", "a null value, which install leaves unset, does not fail validation")
create("4.0.0", wrong)
# Since I58 the row is found when the version is validated, with its place, not at install.
found = [issue for issue in validate("4.0.0")["issues"] if issue["severity"] == "ERROR"]
check(found and found[0]["path"] == "reference_data[0].rows[2]" and "XHKG" in found[0]["message"]
      and "expected integer" in found[0]["message"], "a row that breaks its type's rules fails validation, naming the row", found)
refused = client.post("/ontology-packages/markets/versions/4.0.0/publish", json={})
check(refused.status_code >= 400 and rows()["mkt__Exchange.XNAS"][1] is True and "mkt__Exchange.XHKG" not in rows(),
      "so it cannot be published, and nothing is written", refused.text[:300])

print(f"package reference data: {passed} checks passed")
