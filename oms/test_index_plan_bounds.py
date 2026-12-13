"""Materializing plans indexes for the properties as this pass leaves them, in one read.

Materializing a project's semantic definitions plans an index for each active indexed property.
It found those properties with a query, but the properties it had just written were not flushed
yet, so the query saw the table as it stood before the pass. A property made indexed was planned
only on the next pass, and a property archived by this pass was still planned. Each plan also
read its index definition with its own query. The properties now come from the rows the pass
already holds, and the project's index definitions are read once. Checked against the plans
worked out here, and measured as the number of statements.

Run from the repository root:  python oms/test_index_plan_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'index_plan_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app import ontology_runtime_v1 as runtime_v1  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_runtime_v1 import OntologyIndexDefinition, OntologyPropertyDefinition  # noqa: E402

client = TestClient(app)
PROJECT = "index_plans"
TYPES = 40
PROPERTIES = 15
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


def declare(type_id, names, indexed):
    with SessionLocal() as db:
        db.get(models.ObjectType, type_id).properties = {
            name: {"base_type": "string", "indexed": name in indexed} for name in names}
        db.commit()


def materialize(object_type_ids=None):
    with SessionLocal() as db:
        with StatementCount() as counted:
            runtime_v1.materialize_semantic_definitions(db, project_id=PROJECT, actor="test", object_type_ids=object_type_ids)
            db.flush()
        db.commit()
    return counted.count


def plans():
    with SessionLocal() as db:
        return {(row.object_type_id, row.property_name) for row in db.query(OntologyIndexDefinition).filter(
            OntologyIndexDefinition.project_id == PROJECT)}


# One type: the first pass plans the indexed property it creates.
with SessionLocal() as db:
    db.add(models.ObjectType(id="small", project_id=PROJECT, display_name="small", description=None,
                             properties={"a": {"base_type": "string", "indexed": True}, "c": {"base_type": "string"}},
                             created_at=1, updated_at=1))
    db.commit()
materialize()
check(plans() == {("small", "a")}, "the first pass plans the indexed property it creates", plans())

# Replacing `a` with a new indexed `b` plans `b` in the same pass and does not plan `a` again.
declare("small", ["b", "c"], {"b"})
with SessionLocal() as db:
    db.query(OntologyIndexDefinition).filter(OntologyIndexDefinition.project_id == PROJECT).delete()
    db.commit()
materialize()
check(plans() == {("small", "b")}, "a property archived in this pass is not planned, a new one is", plans())
with SessionLocal() as db:
    statuses = {row.property_name: row.status for row in db.query(OntologyPropertyDefinition).filter(
        OntologyPropertyDefinition.project_id == PROJECT)}
check(statuses == {"a": "ARCHIVED", "b": "ACTIVE", "c": "ACTIVE"}, "property statuses", statuses)

# Turning indexing on for an existing property plans it in the same pass.
declare("small", ["b", "c"], {"b", "c"})
materialize()
check(plans() == {("small", "b"), ("small", "c")}, "a property made indexed is planned in the same pass", plans())

# A selected pass plans only the selected types.
with SessionLocal() as db:
    db.add(models.ObjectType(id="other", project_id=PROJECT, display_name="other", description=None,
                             properties={"x": {"base_type": "string", "indexed": True}}, created_at=1, updated_at=1))
    db.commit()
materialize(["small"])
check(("other", "x") not in plans(), "a type outside the selection is not planned", plans())
materialize(["other"])
check(("other", "x") in plans(), "the selected type is planned", plans())

# Many indexed properties: the plans are read once, not once each.
type_ids = [f"bulk_{i:03d}" for i in range(TYPES)]
names = [f"p{j:02d}" for j in range(PROPERTIES)]
with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": PROJECT, "display_name": type_id, "description": None,
         "properties": {name: {"base_type": "string", "indexed": True} for name in names},
         "created_at": 1, "updated_at": 1} for type_id in type_ids])
    db.commit()
first = materialize()
check({(t, n) for t in type_ids for n in names} <= plans(), "every bulk property is planned in the first pass")
again = materialize()
check(again <= STATEMENT_CEILING, "a repeat pass over many indexed properties stays bounded", again)
check(len(plans()) == TYPES * PROPERTIES + 3, "a repeat pass adds no plans", len(plans()))

print(f"index plan bounds: {passed} checks passed; a repeat pass over {TYPES * PROPERTIES} indexed properties took "
      f"{again} statements (ceiling {STATEMENT_CEILING}), the first {first}.")
tmpdir.cleanup()
