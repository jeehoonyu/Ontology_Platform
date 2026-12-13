"""Archiving property definitions stays one batch however the rows stood before.

Materializing a project's semantic definitions archives every property definition that its
object types no longer declare. It re-stamped rows that were already archived as well, so one
pass wrote two kinds of UPDATE, timestamp only for the old ones and status with timestamp for the
new ones. Those rows lie mixed together by primary key, so the flush split them into one
statement per run of rows. The runtime's clock also counts whole seconds, so a row last written
in the same second as the pass dropped the timestamp from its UPDATE and split the batch again.
Rows that are already archived are now left as they are, and every newly archived row carries
the same columns. Archived rows can still share a flush with the declared properties' own
updates, which this test keeps out of the way by leaving the declared property unchanged. Measured as the number of statements, and checked against the statuses worked
out here.

Run from the repository root:  python oms/test_property_archive_bounds.py
"""
import hashlib
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_archive_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app import ontology_runtime_v1 as runtime_v1  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_runtime_v1 import OntologyPropertyDefinition  # noqa: E402

client = TestClient(app)
TYPES = 50
PROPERTIES = 40
PROJECT = "archive_bounds"
STATEMENT_CEILING = 40
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


def even(text):
    return hashlib.sha256(text.encode()).digest()[0] % 2 == 0


def props(names):
    return {name: {"base_type": "string"} for name in names}


type_ids = [f"archive_type_{i:03d}" for i in range(TYPES)]
all_names = [f"p{j:03d}" for j in range(PROPERTIES)]
kept = all_names[:1]
first_drop = all_names[1: PROPERTIES // 2]
second_drop = all_names[PROPERTIES // 2:]

with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": PROJECT, "display_name": type_id, "description": None,
         "properties": props(all_names), "created_at": 1, "updated_at": 1}
        for type_id in type_ids])
    db.commit()


def declare(names):
    with SessionLocal() as db:
        for row in db.query(models.ObjectType).filter(models.ObjectType.project_id == PROJECT):
            row.properties = props(names)
        db.commit()


def materialize():
    with SessionLocal() as db:
        runtime_v1.materialize_semantic_definitions(db, project_id=PROJECT, actor="test")
        db.commit()


def statuses():
    with SessionLocal() as db:
        return {(row.object_type_id, row.property_name): row.status
                for row in db.query(OntologyPropertyDefinition).filter(OntologyPropertyDefinition.project_id == PROJECT)}


materialize()
rows = statuses()
check(len(rows) == TYPES * PROPERTIES, "one definition per declared property", len(rows))
check(set(rows.values()) == {"ACTIVE"}, "every declared property is active")

# The first half of the properties are dropped and archived.
declare(kept + second_drop)
materialize()
rows = statuses()
check(all(rows[(t, n)] == "ARCHIVED" for t in type_ids for n in first_drop), "dropped properties are archived")

# The rest but the first are dropped too. The clock is held at one second, and half of the newly
# dropped rows were last written in that second, as on a fast machine. The kept property was too,
# so the pass has nothing to write for it and the archive's own UPDATEs are what is measured.
same_second = 5_000_000_000
with SessionLocal() as db:
    half = [row.id for row in db.query(OntologyPropertyDefinition).filter(
        OntologyPropertyDefinition.project_id == PROJECT,
        OntologyPropertyDefinition.property_name.in_(second_drop)) if even(row.id)]
    db.query(OntologyPropertyDefinition).filter(OntologyPropertyDefinition.id.in_(half)).update(
        {"updated_at": same_second}, synchronize_session=False)
    db.query(OntologyPropertyDefinition).filter(
        OntologyPropertyDefinition.project_id == PROJECT,
        OntologyPropertyDefinition.property_name.in_(kept)).update(
        {"updated_at": same_second}, synchronize_session=False)
    db.commit()
check(0 < len(half) < TYPES * len(second_drop), "some rows share the pass's second", len(half))
declare(kept)
real_now = runtime_v1._now
runtime_v1._now = lambda: same_second
try:
    with SessionLocal() as db:
        with StatementCount() as counted:
            runtime_v1.materialize_semantic_definitions(db, project_id=PROJECT, actor="test")
            db.flush()
        db.commit()
finally:
    runtime_v1._now = real_now
check(counted.count <= STATEMENT_CEILING, "archive statements stay bounded", counted.count)
archive_count = counted.count

rows = statuses()
check(all(rows[(t, n)] == "ARCHIVED" for t in type_ids for n in first_drop), "earlier archived properties stay archived")
check(all(rows[(t, n)] == "ARCHIVED" for t in type_ids for n in second_drop), "newly dropped properties are archived")
check(all(rows[(t, n)] == "ACTIVE" for t in type_ids for n in kept), "declared properties stay active")
with SessionLocal() as db:
    stamps = {row.updated_at for row in db.query(OntologyPropertyDefinition).filter(
        OntologyPropertyDefinition.project_id == PROJECT,
        OntologyPropertyDefinition.property_name.in_(second_drop))}
check(stamps == {same_second}, "newly archived rows carry the pass's time", sorted(stamps)[:3])

print(f"property archive bounds: {passed} checks passed; archiving {TYPES * len(second_drop)} rows beside "
      f"{TYPES * len(first_drop)} already archived took {archive_count} statements (ceiling {STATEMENT_CEILING}).")
tmpdir.cleanup()
