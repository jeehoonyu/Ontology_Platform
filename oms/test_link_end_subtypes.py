"""A link end takes its type or a type below it (F2 of PLAN_EVALS_ROUND_2026-12-28).

D7 let a query ask for a type's subtypes, but every place that checks a link's ends still compared
the object's type with the end's exactly: a package could not link its `Party` end to a bank, and
509 of FIBO's 1,308 links were skipped at load (docs/REAL_ONTOLOGIES_2026-12-24.md). Now, as OWL
reads `rdfs:domain` and `rdfs:range`, an end declared as T takes an object of T or of any type below
T, by the parents an install records, transitively, inside the link type's project only:

  * `POST /links`, the pipeline's `link_objects` (the records load), and an action's `add-link`
    accept a subtype object, and refuse an unrelated type and a type above the end;
  * `GET /ontology/validate`, the health run and an install's link impact count only the links
    that are still wrong;
  * a parent in another project is not followed;
  * a batch of links reads the hierarchy once, not once per link.

  python oms/test_link_end_subtypes.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'link_end_subtypes.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

import ontology_cli  # noqa: E402
from app import models, ontology_health, ontology_interchange as oi, production_auth, runtime, type_hierarchy  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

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
for project in ("models", "desk", "other"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "acme", "display_name": project.title()}),
       f"create project {project}", 201)

MODEL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/fibo-lite#> .
<https://example.org/fibo-lite#> a owl:Ontology .
ex:Party a owl:Class .
ex:Organization a owl:Class ; rdfs:subClassOf ex:Party .
ex:Bank a owl:Class ; rdfs:subClassOf ex:Organization .
ex:Person a owl:Class ; rdfs:subClassOf ex:Party .
ex:Account a owl:Class .
ex:name a owl:DatatypeProperty ; rdfs:domain ex:Party ; rdfs:range xsd:string .
ex:number a owl:DatatypeProperty ; rdfs:domain ex:Account ; rdfs:range xsd:string .
ex:holds a owl:ObjectProperty ; rdfs:domain ex:Party ; rdfs:range ex:Account .
ex:servicedBy a owl:ObjectProperty ; rdfs:domain ex:Account ; rdfs:range ex:Bank .
"""
manifest = oi.import_text(MODEL, "turtle", package_id="parties").manifest
ends = {item["id"]: (item["source_object_type_id"], item["target_object_type_id"]) for item in manifest["link_types"]}
check(ends == {"holds": ("Party", "Account"), "servicedBy": ("Account", "Bank")}, "the model's link types", ends)

ok(client.post("/ontology-packages", json={"id": "parties", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Parties"}), "create package", 201)
created = ok(client.post("/ontology-packages/parties/versions", json={"version": "1.0.0", "manifest": manifest}), "import version", 201)
check(created["validation"]["status"] == "PASS", "the version validates", created["validation"])
ok(client.post("/ontology-packages/parties/versions/1.0.0/publish", json={"expected_checksum": created["checksum"]}), "publish")
ok(client.post("/ontology-packages/parties/versions/1.0.0/install", json={"target_project_id": "desk", "namespace": "f"}),
   "install under namespace f", 201)


def make(object_id, type_id, project="desk"):
    properties = {"name": object_id} if type_id != "f__Account" else {"number": object_id}
    ok(client.post("/objects", json={"id": object_id, "project_id": project, "object_type_id": type_id,
                                     "properties": {"id": object_id, **properties}}), f"create {object_id}")


for object_id, type_id in (("party", "f__Party"), ("org", "f__Organization"), ("bank", "f__Bank"), ("ada", "f__Person"),
                           ("acct", "f__Account"), ("acct2", "f__Account")):
    make(object_id, type_id)


def link(link_type, source, target, expect=200, label=None):
    return ok(client.post("/links", json={"project_id": "desk", "link_type_id": link_type,
                                          "source_object_id": source, "target_object_id": target}),
              label or f"{link_type} {source} -> {target}", expect)


# --- POST /links ---------------------------------------------------------------------------------

link("f__holds", "party", "acct", label="an end's own type is accepted, as before")
link("f__holds", "ada", "acct", label="a Person (a type below Party) may hold an account")
link("f__holds", "bank", "acct", label="a Bank, two levels below Party, may hold an account")
link("f__servicedBy", "acct", "bank", label="a Bank end takes a Bank")
refused = link("f__holds", "acct2", "acct", 422, "an Account, unrelated to Party, is refused")
check(any("expected 'f__Party' or a type below it" in message for message in refused["detail"]),
      "the refusal names the end type", refused)
link("f__servicedBy", "acct", "party", 422, "a Party, above the Bank end, is refused")
link("f__servicedBy", "acct", "org", 422, "an Organization, above the Bank end, is refused")
link("f__servicedBy", "ada", "bank", 422, "a Person at the Account end is refused")

# --- A hierarchy is never read across projects ---------------------------------------------------
# `o__Hub` in another project names desk's Party as its parent, and desk's `f__Rogue` names o__Hub.
# Rogue reaches Party only through the other project, so it is not a Party.
with SessionLocal() as db:
    db.add(models.ObjectType(id="o__Hub", project_id="other", display_name="Hub", description=None,
                             properties={"name": {"type": "string"}, "__manager": {"parents": ["f__Party"]}},
                             created_at=0, updated_at=0))
    db.add(models.ObjectType(id="f__Rogue", project_id="desk", display_name="Rogue", description=None,
                             properties={"name": {"type": "string"}, "__manager": {"parents": ["o__Hub"]}},
                             created_at=0, updated_at=0))
    db.commit()
    ancestry = type_hierarchy.Ancestry(db, "desk")
    check(not ancestry.is_a("f__Rogue", "f__Party") and ancestry.above("f__Rogue") == set(),
          "a parent in another project is not followed", ancestry.above("f__Rogue"))
    check(ancestry.is_a("f__Bank", "f__Party") and not ancestry.is_a("f__Party", "f__Bank"),
          "the walk is upward only", ancestry.above("f__Bank"))
    check(not type_hierarchy.Ancestry(db, "other").is_a("f__Bank", "f__Party"),
          "desk's hierarchy is not read for another project", None)
make("rogue", "f__Rogue")
link("f__holds", "rogue", "acct", 422, "a type whose chain to Party leaves the project is refused")

# A cycle in recorded parents ends.
with SessionLocal() as db:
    db.add(models.ObjectType(id="f__Loop1", project_id="desk", display_name="Loop1", description=None,
                             properties={"__manager": {"parents": ["f__Loop2"]}}, created_at=0, updated_at=0))
    db.add(models.ObjectType(id="f__Loop2", project_id="desk", display_name="Loop2", description=None,
                             properties={"__manager": {"parents": ["f__Loop1", "f__Party"]}}, created_at=0, updated_at=0))
    db.commit()
    check(type_hierarchy.Ancestry(db, "desk").above("f__Loop1") == {"f__Loop2", "f__Party"}, "a cycle in parents ends", None)

# --- An action's add-link ------------------------------------------------------------------------
ok(client.post("/action-types", json={
    "id": "link_holder", "project_id": "desk", "display_name": "Link holder", "description": "",
    "parameters": {"holder": {"type": "objectReference", "required": True}, "account": {"type": "objectReference", "required": True}},
    "rules": {"mutations": [{"op": "add-link", "link_type_id": "f__holds", "source_object_id": "$holder",
                             "target_object_id": "$account"}]}}), "create add-link action")
applied = ok(client.post("/ontology/action-types/link_holder/execute", json={"parameters": {"holder": "org", "account": "acct2"}}),
             "an action links an Organization at the Party end")
check(applied["links_changed"] == ["f__holds:org:acct2"], "the action's link is made", applied)
ok(client.post("/ontology/action-types/link_holder/execute", json={"parameters": {"holder": "acct", "account": "acct2"}}),
   "an action may not link an Account at the Party end, as POST /links may not", 422)

# --- The records load: the pipeline's link_objects -----------------------------------------------
# A small fixture of individuals, as FIBO's: the link rows name objects of types below the ends.
DATA = """@prefix ex: <https://example.org/fibo-lite#> .
ex:RBC a ex:Bank ; ex:name "RBC" ; ex:holds ex:A1 .
ex:Lin a ex:Person ; ex:name "Lin" ; ex:holds ex:A1 .
ex:Org1 a ex:Organization ; ex:name "Org1" ; ex:holds ex:A2 .
ex:A1 a ex:Account ; ex:number "A1" ; ex:servicedBy ex:RBC .
ex:A2 a ex:Account ; ex:number "A2" .
"""
records = oi.triples_to_records(oi.parse_turtle(DATA), model=oi.parse_turtle(MODEL))
check(records["link_counts"] == {"holds": 3, "servicedBy": 1}, "the fixture gives four link rows", records["link_counts"])


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:800]}")
    return response.json()


folder = Path(tmpdir.name)
(folder / "model.ttl").write_text(MODEL, encoding="utf-8")
(folder / "data.ttl").write_text(DATA, encoding="utf-8")
with patch("ontology_cli._call", side_effect=through_app):
    loaded = ontology_cli.execute(ontology_cli.build_parser().parse_args(
        ["add-data", "--input", str(folder / "data.ttl"), "--model", str(folder / "model.ttl"),
         "--project", "desk", "--namespace", "f"]))
check(loaded["failed"] == 0, "the load succeeds", loaded)
links_loaded = {item["target"]: (item["links_created"], item["links_skipped"]) for item in loaded["loaded"] if item["kind"] == "links"}
check(links_loaded == {"f__holds": (3, 0), "f__servicedBy": (1, 0)},
      "every link whose end is an object of a subtype loads; none is skipped", links_loaded)

# --- What reads stored links: validation, health, install impact ---------------------------------
# One wrong link stored by a writer that skipped the check (as an old one would be).
with SessionLocal() as db:
    db.add(models.LinkInstance(id="wrong", project_id="desk", link_type_id="f__holds", source_object_id="acct",
                               target_object_id="acct2", properties={}, created_at=0))
    db.commit()
report = ok(client.get("/ontology/validate", params={"project_id": "desk"}), "validate desk")
mismatches = sorted(issue["resource_id"] for issue in report["issues"]
                    if issue["code"] in ("link_source_type_mismatch", "link_target_type_mismatch"))
check(mismatches == ["wrong"], "validation flags the wrong link only, not the subtype links", mismatches)
health = ok(client.post("/ontology/health/run", json={"project_id": "desk"}), "health run")
wrong_ends = {item["resource_id"]: item["count"] for item in health["findings"] if item["code"] == "LINK_END_TYPE_MISMATCH"}
check(wrong_ends == {"f__holds": 1}, "the health run counts the wrong link only", wrong_ends)
with SessionLocal() as db:
    counts = ontology_health.link_rule_counts(db, "desk", ["f__holds", "f__servicedBy"])
check(counts["f__holds"]["mismatched"] == 1 and counts["f__servicedBy"]["mismatched"] == 0,
      "an install's link impact counts the wrong link only", counts)
with SessionLocal() as db:
    db.query(models.LinkInstance).filter(models.LinkInstance.id == "wrong").delete()
    db.commit()

# --- A batch reads the hierarchy once ------------------------------------------------------------


class Statements:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)

    def _listener(self, *args, **kwargs):
        self.count += 1


def bulk(size):
    """`size` links of holds from objects of three types below Party, written as one pipeline batch."""
    kinds = ("f__Person", "f__Organization", "f__Bank")
    with SessionLocal() as db:
        for n in range(size):
            for prefix, type_id in (("h", kinds[n % 3]), ("a", "f__Account")):
                db.add(models.ObjectInstance(id=f"{prefix}{size}.{n}", project_id="desk", object_type_id=type_id,
                                             properties={"name": "x"} if prefix == "h" else {"number": "x"},
                                             lineage={}, created_at=0, updated_at=0))
        db.commit()
        rows = [{"source": f"h{size}.{n}", "target": f"a{size}.{n}"} for n in range(size)]
        rows.append({"source": f"a{size}.0", "target": f"a{size}.1"})  # an Account at the Party end
        step = {"operation": "link_objects", "link_type_id": "f__holds",
                "source_object_id_field": "source", "target_object_id_field": "target"}
        with Statements() as statements:
            _records, metrics = runtime.hydrate_links(db, rows, step)
            db.flush()
        db.rollback()
    return statements.count, metrics


small_count, small = bulk(30)

large_count, large = bulk(450)
check(small == {"materialized_links": 30, "skipped_links": 1} and large == {"materialized_links": 450, "skipped_links": 1},
      "a batch links every subtype object and skips the unrelated one", (small, large))
check(large_count <= small_count + 2,
      "the statements of a batch do not grow with its links (no read per link)", (small_count, large_count))

print(f"link end subtypes: {passed} checks passed (a batch of 30 links: {small_count} statements, of 450: {large_count})")
