"""A package uses the types of a package it depends on (I22).

PLAN_MIDTERM_2026-12-24 P1. A second project's model points at a shared model instead of
copying it: `signals` links each signal to a ticker of `equities`, and its action changes an
`equities` ticker. What is checked:

  * Validation takes `<package_id>:<type_id>` for a link end or an action mutation only when
    the package declares that dependency and the dependency's published version has the type.
  * Install resolves the reference to the dependency's installation in the same project:
    the link joins `sig__Signal` to `eq__Ticker`, and the action changes `eq__Ticker`.
  * Data loads across the two namespaces and passes the health run.
  * Export names the dependency's type by that version's IRI, and an import reads it back:
    the same checksum through the platform's own annotations, and the same reference and
    dependency from the standard triples alone.
  * A dependency cannot be rolled back under a package that depends on it, and an upgrade of
    it names the packages still declaring the version it replaces.

  python oms/test_package_dependencies.py
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'package_dependencies.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import models, ontology_interchange as oi, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


def checksum(manifest):
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


client = TestClient(app)
ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
dana = production_auth.Principal("dana", "Dana", "dana@example.test", ["administrator"],
                                 ["view", "edit", "execute", "publish", "deploy", "export", "restore", "administer"],
                                 organization_id="acme", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: dana
for project in ("models", "desk"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "acme", "display_name": project.title()}),
       "create project", 201)

EQUITIES = {"schema_version": 1, "package_id": "equities", "object_types": [{
    "id": "Ticker", "display_name": "Ticker", "description": "A listed share", "primary_key": "symbol", "title_key": "symbol",
    "properties": {"symbol": {"type": "string", "base_type": "string", "required": True, "pattern": "^[A-Z]+$"},
                   "watched": {"type": "boolean", "base_type": "boolean", "required": False}}}],
    "link_types": [], "action_types": []}


def signals(dependencies, about_target="equities:Ticker", mutation_target="equities:Ticker"):
    return {"schema_version": 1, "package_id": "signals", "dependencies": dependencies,
            "object_types": [{"id": "Signal", "display_name": "Signal", "description": "A buy or sell call", "primary_key": "id",
                              "title_key": "id",
                              "properties": {"id": {"type": "string", "base_type": "string", "required": True},
                                             "action": {"type": "string", "base_type": "string", "required": True, "enum": ["BUY", "SELL"]}}}],
            "link_types": [{"id": "about", "display_name": "About", "description": "The ticker a signal is about",
                            "source_object_type_id": "Signal", "target_object_type_id": about_target, "cardinality": "MANY_TO_ONE"}],
            "action_types": [{"id": "watch", "display_name": "Watch", "description": "Mark a ticker as watched", "parameters": {},
                              "rules": {"object_mutations": [{"object_type_id": mutation_target, "operation": "update",
                                                              "properties": {"watched": True}}]}}]}


for package_id, title in (("equities", "Equities"), ("signals", "Signals")):
    ok(client.post("/ontology-packages", json={"id": package_id, "organization_id": "acme", "owning_project_id": "models",
                                               "display_name": title}), f"create {package_id}", 201)
equities = ok(client.post("/ontology-packages/equities/versions", json={"version": "1.0.0", "manifest": EQUITIES}), "equities 1.0.0", 201)
ok(client.post("/ontology-packages/equities/versions/1.0.0/publish", json={"expected_checksum": equities["checksum"]}), "publish it")

# --- 1. Validation ---------------------------------------------------------------------------------

DEPENDS = [{"package_id": "equities", "version": "1.0.0"}]
undeclared = ok(client.post("/ontology-packages/signals/versions", json={"version": "0.1.0", "manifest": signals([])}),
                "a version that names equities without depending on it", 201)
check(undeclared["validation"]["status"] == "FAIL"
      and {issue["path"] for issue in undeclared["validation"]["issues"]} == {"link_types[0]", "action_types[0].rules.object_mutations[0]"},
      "I22: fails on the link and on the mutation", undeclared["validation"]["issues"])
missing = ok(client.post("/ontology-packages/signals/versions",
                         json={"version": "0.2.0", "manifest": signals(DEPENDS, about_target="equities:Bond")}),
             "a version naming a type equities does not have", 201)
check(missing["validation"]["status"] == "FAIL" and [issue["path"] for issue in missing["validation"]["issues"]] == ["link_types[0]"],
      "fails on that link", missing["validation"]["issues"])
version = ok(client.post("/ontology-packages/signals/versions", json={"version": "1.0.0", "manifest": signals(DEPENDS)}),
             "a version that declares equities and names its Ticker", 201)
check(version["validation"]["status"] == "PASS", "passes", version["validation"])
ok(client.post("/ontology-packages/signals/versions/1.0.0/publish", json={"expected_checksum": version["checksum"]}), "publish it")

# --- 2. Install ------------------------------------------------------------------------------------

ok(client.post("/ontology-packages/signals/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "sig"}),
   "signals cannot install before equities", 409)
ok(client.post("/ontology-packages/equities/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "eq"}),
   "install equities", 201)
ok(client.post("/ontology-packages/signals/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "sig"}),
   "then signals", 201)
with SessionLocal() as db:
    about = db.get(models.LinkType, "sig__about")
    check(about.source_object_type_id == "sig__Signal" and about.target_object_type_id == "eq__Ticker" and about.project_id == "desk",
          "I22: the link joins the signal type to equities' installed ticker type", (about.source_object_type_id, about.target_object_type_id))
    watch = db.get(models.ActionType, "sig__watch")
    check(watch.rules["object_mutations"][0]["object_type_id"] == "eq__Ticker", "and the action changes equities' ticker type",
          watch.rules["object_mutations"])

# --- 3. Data across the two namespaces -----------------------------------------------------------------


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    tickers, calls = Path(folder) / "eq", Path(folder) / "sig"
    tickers.mkdir()
    calls.mkdir()
    (tickers / "Ticker.json").write_text(json.dumps([{"id": "AAPL", "symbol": "AAPL"}, {"id": "MSFT", "symbol": "MSFT"}]), encoding="utf-8")
    (calls / "Signal.json").write_text(json.dumps([{"id": "s1", "action": "BUY"}, {"id": "s2", "action": "SELL"}]), encoding="utf-8")
    (calls / "about.links.json").write_text(json.dumps([{"source_id": "s1", "target_id": "AAPL"}, {"source_id": "s2", "target_id": "MSFT"}]),
                                             encoding="utf-8")
    loaded = cli("load-records", "--records-dir", str(tickers), "--project", "desk", "--namespace", "eq")
    check(loaded["failed"] == 0, "the tickers load", loaded)
    loaded = cli("load-records", "--records-dir", str(calls), "--project", "desk", "--namespace", "sig")
    check(loaded["failed"] == 0 and sum(item["links_created"] for item in loaded["loaded"]) == 2,
          "the signals load, with a link from each to its ticker", loaded["loaded"])
health = ok(client.post("/ontology/health/run", json={"project_id": "desk"}), "health run")
check([finding["code"] for finding in health["findings"] if finding["severity"] == "ERROR"] == [] and health["metrics"]["links"] == 2,
      "with no error across the two packages", health["findings"])

# --- 4. Export and import -----------------------------------------------------------------------------

exported = ok(client.get("/ontology-packages/signals/versions/1.0.0/export/rdf?format=turtle"), "export signals")
check("urn:ontology-platform:package:equities:1.0.0:Ticker" in exported["content"]
      and "urn:ontology-platform:package:equities:1.0.0>" in exported["content"],
      "the export names equities' ticker by its version's IRI, and imports that version", exported["content"][:600])
ok(client.post("/ontology-packages", json={"id": "signals_copy", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Signals copy"}), "create a package for the copy", 201)
copy = ok(client.post("/ontology-packages/signals_copy/versions/import-rdf",
                      json={"version": "1.0.0", "format": "turtle", "content": exported["content"]}), "import the export", 201)
check(copy["checksum"] == checksum(dict(version["manifest"], package_id="signals_copy")) and copy["validation"]["status"] == "PASS",
      "it reads back as the same manifest", copy["validation"])
standard = oi.triples_to_manifest([triple for triple in oi.parse_turtle(exported["content"]) if not triple[1].value.startswith(oi.OP)],
                                  package_id="signals_copy")
link = next(item for item in standard.manifest["link_types"] if item["id"] == "about")
check(link["source_object_type_id"] == "Signal" and link["target_object_type_id"] == "equities:Ticker"
      and standard.manifest["dependencies"] == DEPENDS,
      "from the standard triples alone, the link still names equities' ticker, and equities is a dependency",
      (link, standard.manifest.get("dependencies")))

# --- 5. Rollback and upgrade of the dependency ---------------------------------------------------------

installations = {(row["package_id"], row["status"]): row for row in ok(client.get("/ontology-package-installations?project_id=desk"), "list")}
refused = ok(client.post(f"/ontology-package-installations/{installations[('equities', 'ACTIVE')]['id']}/rollback"),
             "equities cannot be rolled back under signals", 409)
check(refused["detail"]["dependent_package_id"] == "signals", "and the answer names signals", refused["detail"])
EQUITIES_11 = json.loads(json.dumps(EQUITIES))
EQUITIES_11["object_types"][0]["properties"]["sector"] = {"type": "string", "base_type": "string", "required": False}
newer = ok(client.post("/ontology-packages/equities/versions", json={"version": "1.1.0", "manifest": EQUITIES_11}), "equities 1.1.0", 201)
ok(client.post("/ontology-packages/equities/versions/1.1.0/publish", json={"expected_checksum": newer["checksum"]}), "publish it")
upgrade = ok(client.post("/ontology-packages/equities/versions/1.1.0/install", json={"target_project_id": "desk", "namespace": "eq"}),
             "upgrade equities under signals", 201)
check(upgrade["impact"]["dependents_on_previous_version"] == ["signals"],
      "the upgrade names signals, which still declares 1.0.0", upgrade["impact"])
with SessionLocal() as db:
    check(db.get(models.LinkType, "sig__about").target_object_type_id == "eq__Ticker", "and signals' link still joins the ticker type")

print(f"package dependencies: {passed} checks passed")
