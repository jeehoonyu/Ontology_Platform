"""A property can be unique across a type's objects (I38).

PLAN_MIDTERM_2026-12-24 P22. Identifiers such as an LEI or an ISIN are unique by definition, and
OWL says so with owl:InverseFunctionalProperty, but only the primary key was ever checked for
duplicates, and only by one create route. A property now declares `unique`: every create and
update through the shared write path refuses a value another object of the type holds (a batch
that repeats a value in one transaction included), the health run counts stored duplicates, OWL
import and export carry it as owl:InverseFunctionalProperty, the editor sets it, and the
version diff calls adding it breaking.

  python oms/test_unique_properties.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'unique.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import models, object_writes, ontology_interchange as oi, ontology_package_diff as pd  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/object-types", json={"id": "company", "project_id": "default", "display_name": "Company",
                                      "properties": {"code": {"type": "string"}}}), "create a type")
ok(client.post("/ontology/object-types/company/properties", json={"name": "lei", "base_type": "string", "unique": True}),
   "I38: a property declares that it is unique")
ok(client.post("/ontology/object-types/company/properties", json={"name": "city", "base_type": "string"}), "and an ordinary one")


def write(object_id, properties, expect):
    return ok(client.post("/objects", json={"id": object_id, "project_id": "default", "object_type_id": "company",
                                            "properties": {"code": object_id, **properties}}), f"write {object_id} {properties}", expect)


write("c1", {"lei": "529900T8BM49AURSDO55", "city": "Seoul"}, 200)
refused = write("c2", {"lei": "529900T8BM49AURSDO55"}, 422)
check("must be unique" in json.dumps(refused), "a second object with the same LEI is refused, and says why", refused)
write("c2", {"lei": "5493001KJTIIGC8Y1R12"}, 200)
write("c3", {"city": "Seoul"}, 200)  # no value: nothing to compare
write("c4", {"city": "Seoul"}, 200)  # and an ordinary property may repeat

with SessionLocal() as db:
    c2 = db.get(models.ObjectInstance, "c2")
    try:
        object_writes.update_object(db, c2, properties={"lei": "529900T8BM49AURSDO55"}, actor="test",
                                    event_type="updated", source_type="test")
        check(False, "an update to a held value is refused")
    except HTTPException as exc:
        check(exc.status_code == 422, "an update to a held value is refused")
    db.rollback()
    c1 = db.get(models.ObjectInstance, "c1")
    object_writes.update_object(db, c1, properties={"city": "Busan"}, actor="test", event_type="updated", source_type="test")
    check(True, "an update that leaves the unique value as it is passes")
    db.rollback()
    object_writes.create_object(db, object_id="b1", object_type_id="company", project_id="default",
                                properties={"code": "b1", "lei": "BATCH"}, actor="test", event_type="created", source_type="test")
    try:
        object_writes.create_object(db, object_id="b2", object_type_id="company", project_id="default",
                                    properties={"code": "b2", "lei": "BATCH"}, actor="test", event_type="created", source_type="test")
        check(False, "a batch that repeats a value in one transaction is refused")
    except HTTPException as exc:
        check(exc.status_code == 422, "a batch that repeats a value in one transaction is refused")
    db.rollback()

    # Updates earlier in the same transaction are changed rows, not new ones, and are held too.
    a, b = db.get(models.ObjectInstance, "c1"), db.get(models.ObjectInstance, "c2")
    object_writes.update_object(db, a, properties={"lei": "MOVED"}, actor="test", event_type="updated", source_type="test")
    try:
        object_writes.update_object(db, b, properties={"lei": "MOVED"}, actor="test", event_type="updated", source_type="test")
        check(False, "a second update to a value an earlier update in the transaction set is refused")
    except HTTPException as exc:
        check(exc.status_code == 422, "a second update to a value an earlier update in the transaction set is refused")
    db.rollback()
    a = db.get(models.ObjectInstance, "c1")
    object_writes.update_object(db, a, properties={"lei": "MOVED"}, actor="test", event_type="updated", source_type="test")
    try:
        object_writes.create_object(db, object_id="b3", object_type_id="company", project_id="default",
                                    properties={"code": "b3", "lei": "MOVED"}, actor="test", event_type="created", source_type="test")
        check(False, "and so is a create after such an update")
    except HTTPException as exc:
        check(exc.status_code == 422, "and so is a create after such an update")
    db.rollback()

# A long batch reads the property's values once, and stays exact.
from sqlalchemy import event  # noqa: E402

from app.database import engine  # noqa: E402

with SessionLocal() as db:
    statements = []
    listener = lambda conn, cursor, statement, *rest: statements.append(statement)  # noqa: E731
    event.listen(engine, "before_cursor_execute", listener)
    try:
        for index in range(60):
            object_writes.create_object(db, object_id=f"batch{index}", object_type_id="company", project_id="default",
                                        properties={"code": f"batch{index}", "lei": f"LEI{index}"}, actor="test",
                                        event_type="created", source_type="test")
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    scans = [statement for statement in statements if "FROM object_instances" in statement and "SELECT" in statement]
    check(len(scans) <= object_writes.UNIQUE_CACHE_AFTER + 2,
          "a batch of 60 unique writes reads the type about 20 times, not 60", len(scans))
    try:
        object_writes.create_object(db, object_id="batch_dup", object_type_id="company", project_id="default",
                                    properties={"code": "batch_dup", "lei": "LEI7"}, actor="test", event_type="created", source_type="test")
        check(False, "a repeat late in a long batch is still refused")
    except HTTPException as exc:
        check(exc.status_code == 422, "a repeat late in a long batch is still refused")
    db.delete(db.get(models.ObjectInstance, "batch8"))
    object_writes.create_object(db, object_id="batch_reuse", object_type_id="company", project_id="default",
                                properties={"code": "batch_reuse", "lei": "LEI8"}, actor="test", event_type="created", source_type="test")
    check(True, "a value freed by a delete in the same transaction may be taken again")
    b10 = db.get(models.ObjectInstance, "batch10")
    object_writes.update_object(db, b10, properties={"lei": "LEI10b"}, actor="test", event_type="updated", source_type="test")
    object_writes.create_object(db, object_id="batch_moved", object_type_id="company", project_id="default",
                                properties={"code": "batch_moved", "lei": "LEI10"}, actor="test", event_type="created", source_type="test")
    check(True, "and so may a value an update moved away")
    db.rollback()
check(SessionLocal().info.get("unique_values") is None, "the kept values do not outlive the transaction")

# Stored duplicates, written before the rule, are counted.
with SessionLocal() as db:
    for object_id in ("d1", "d2", "d3"):
        db.add(models.ObjectInstance(id=object_id, project_id="default", object_type_id="company",
                                     properties={"code": object_id, "lei": "DUPLICATE"}, created_at=0, updated_at=0))
    db.commit()
run = ok(client.post("/ontology/health/run", json={"project_id": "default", "object_type_id": "company"}), "run the health check")
finding = next(item for item in run["findings"] if item["code"] == "VALUE_RULE_VIOLATION")
check("lei (unique): 2" in finding["detail"], "the health run counts two objects beyond the first holding one value", finding["detail"])
report = ok(client.get(f"/ontology/health/runs/{run['id']}/validation-report"), "read the SHACL validation report")
check("sh:MaxCountConstraintComponent" in json.dumps(report), "and the report names SHACL's component for it")

# Turning it off lets values repeat again.
ok(client.patch("/ontology/object-types/company/properties/lei", json={"unique": False}), "turn uniqueness off")
write("c5", {"lei": "529900T8BM49AURSDO55"}, 200)

# OWL carries it, and the diff classifies it.
manifest = {"schema_version": 1, "package_id": "entities", "object_types": [
    {"id": "Company", "display_name": "Company", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True},
                    "lei": {"type": "string", "base_type": "string", "unique": True}}}]}
turtle = oi.export_manifest(manifest, package_id="entities", version="1.0.0", fmt="turtle")
check("owl:InverseFunctionalProperty" in turtle, "the export states it as owl:InverseFunctionalProperty")
standard = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
again = oi.triples_to_manifest(standard, package_id="entities").manifest["object_types"][0]["properties"]
check(again["lei"].get("unique") is True and not again["code"].get("unique"), "and a standard reader gets it back", again)
check("sh:targetObjectsOf pkg:Company-lei" in turtle and "sh:inversePath pkg:Company-lei" in turtle,
      "and in SHACL's terms, as at most one subject per value on the inverse path")
shacl_only = """@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix ex: <https://example.org/securities#> .
ex:SecurityShape a sh:NodeShape ; sh:targetClass ex:Security ; sh:property [ sh:path ex:isin ; sh:datatype xsd:string ] .
ex:IsinIsUnique a sh:NodeShape ; sh:targetObjectsOf ex:isin ; sh:property [ sh:path [ sh:inversePath ex:isin ] ; sh:maxCount 1 ] .
"""
read = oi.import_text(shacl_only, "turtle", package_id="securities")
check(read.manifest["object_types"][0]["properties"]["isin"].get("unique") is True
      and not any(note["code"] == "COMPLEX_PATH" for note in read.report["notes"]),
      "a SHACL file that states uniqueness that way imports it", read.report["notes"])
plain = json.loads(json.dumps(manifest))
del plain["object_types"][0]["properties"]["lei"]["unique"]
check(pd.diff_manifests(plain, manifest)["breaking"] is True and pd.diff_manifests(manifest, plain)["breaking"] is False,
      "making a property unique is breaking, and dropping it is not")

print(f"unique properties: {passed} checks passed")
