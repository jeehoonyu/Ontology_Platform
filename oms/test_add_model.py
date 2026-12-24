"""One command adds another project's model (I31).

PLAN_MIDTERM_2026-12-24 P15. docs/ADDING_A_PROJECT.md took five calls to bring a model in:
create the package, import the file, read the validation, publish, install. `ontology_cli.py
add-model` does them in order and stops at the first refusal, saying which step and why. It
runs here through the app instead of a server.

  python oms/test_add_model.py
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'add_model.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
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
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


MODEL = """@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix fx: <https://example.org/fx#> .
fx:Currency a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty fx:symbol ; owl:cardinality 1 ] .
fx:symbol a owl:DatatypeProperty ; rdfs:domain fx:Currency ; rdfs:range xsd:string .
fx:USD a fx:Currency ; fx:symbol "$" .
"""
model = Path(tmpdir.name) / "fx.ttl"
model.write_text(MODEL)

first = cli("add-model", "--input", str(model), "--package", "fx", "--version", "1.0.0", "--project", "default",
            "--namespace", "fx", "--individuals")
steps = {step["step"]: step for step in first["steps"]}
check("failed" not in first and list(steps) == ["package", "import", "validate", "publish", "install"],
      "I31: one command creates, imports, validates, publishes and installs", first)
check(steps["package"]["created"] is True and "RESTRICTIONS_READ_AS_SHAPES" in steps["import"]["notes"],
      "it says it created the package, and what the import noted", steps)
check(steps["install"]["reference_data"]["created"] == 1, "the code list's row came with it", steps["install"])
with SessionLocal() as db:
    currency = db.get(models.ObjectType, "fx__Currency")
    check(currency is not None and currency.project_id == "default", "the type is installed in the project")
    check(db.get(models.ObjectInstance, "fx__Currency.USD") is not None, "with its reference row")

# A second version: the package exists, and a dropped row under 1.x is refused at publish.
model.write_text(MODEL.replace('fx:USD a fx:Currency ; fx:symbol "$" .', 'fx:EUR a fx:Currency ; fx:symbol "€" .'))
try:
    cli("add-model", "--input", str(model), "--package", "fx", "--version", "1.1.0", "--project", "default",
        "--namespace", "fx", "--individuals")
    check(False, "a breaking 1.1.0 stops at publish")
except RuntimeError as exc:
    check("409" in str(exc) and "2.0.0" in str(exc), "a breaking 1.1.0 stops at publish, naming the version it needs", str(exc))
second = cli("add-model", "--input", str(model), "--package", "fx", "--version", "2.0.0", "--project", "default",
             "--namespace", "fx", "--individuals")
second_steps = {step["step"]: step for step in second["steps"]}
check(second_steps["package"]["created"] is False and second_steps["publish"]["compared_with"] == "1.0.0"
      and second_steps["install"]["reference_data"] == {"created": 1, "updated": 0, "unchanged": 0, "retired": 1},
      "the same command upgrades: it finds the package, compares with 1.0.0 and installs over it", second_steps)

# A version that does not validate stops before anything is published.
def failing_validation(base_url, path, token=None, payload=None):
    if path.endswith("/validate"):
        return {"status": "FAIL", "issues": [{"severity": "ERROR", "path": "object_types[0]", "message": "made to fail"}]}
    return through_app(base_url, path, token, payload)


def version_status(version):
    from app.ontology_packages import OntologyPackageVersion
    with SessionLocal() as db:
        row = db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == "fx",
                                                      OntologyPackageVersion.version == version).first()
        return row.status if row else None


with patch("ontology_cli._call", side_effect=failing_validation):
    stopped = ontology_cli.execute(ontology_cli.build_parser().parse_args([
        "add-model", "--input", str(model), "--package", "fx", "--version", "3.0.0", "--project", "default", "--namespace", "fx"]))
check(stopped["failed"] == "validate" and stopped["steps"][-1]["errors"][0]["message"] == "made to fail"
      and version_status("3.0.0") == "DRAFT",
      "a version that does not validate is reported and not published", stopped)
check(ontology_cli._rdf_format(Path("x.owl"), None, reading=True) == "rdfxml", "a .owl file is read as RDF/XML")
args = ontology_cli.build_parser().parse_args(["add-model", "--input", "m.owl", "--package", "p", "--version", "1.0.0",
                                               "--project", "x", "--namespace", "n"])
check(args.command == "add-model" and args.owning_project is None and args.organization == "default",
      "add-model is a CLI command, and a new package belongs to the target project unless --owning-project says otherwise")

print(f"add model: {passed} checks passed")
