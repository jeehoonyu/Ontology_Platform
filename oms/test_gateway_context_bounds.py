"""The model gateway reads the objects an inference names in batches.

An inference may name up to 100 ontology objects as context. Each was read on its own, with
its type and a project permission check: about three queries a reference. The objects and
types are now read together, and each project is checked once. Measured as the number of
statements, and checked against the context and the refusals worked out here.

Run from the repository root:  python oms/test_gateway_context_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'gateway_context_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models, model_gateway, property_masking  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402,F401
from app.production_auth import Principal  # noqa: E402

REFS = 100
STATEMENT_CEILING = 12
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


ADMIN = Principal(id="gateway_admin", display_name="Admin", email=None, roles=["admin"], permissions=["*"], project_ids=["*"])
SCOPED = Principal(id="gateway_scoped", display_name="Scoped", email=None, roles=["viewer"], permissions=["view"],
                   project_ids=["default"])

with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": project, "display_name": type_id, "description": None, "properties": {},
         "created_at": 1, "updated_at": 1}
        for type_id, project in (("pump", "default"), ("site", "default"), ("other_pump", "other"))])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"pump_{n:03d}", "project_id": "default", "object_type_id": "pump",
         "properties": {"name": f"Pump {n}", "pressure": n}, "created_at": 1, "updated_at": n}
        for n in range(REFS)] + [
        {"id": "foreign_pump", "project_id": "other", "object_type_id": "other_pump", "properties": {}, "created_at": 1, "updated_at": 1},
        # An instance in this project whose type lives in another: the cross-project reference.
        {"id": "crossed_pump", "project_id": "default", "object_type_id": "other_pump", "properties": {}, "created_at": 1, "updated_at": 1},
    ])
    db.commit()


def refs(ids, type_id="pump", fields=()):
    return [model_gateway.OntologyObjectReference(object_type_id=type_id, object_id=object_id, fields=list(fields)) for object_id in ids]


def context_of(principal, references, project="default"):
    with SessionLocal() as db, StatementCount() as counter:
        try:
            result = model_gateway._ontology_context(db, principal, project, references, property_masking.CLEARED)
        except HTTPException as error:
            return ("refused", error.status_code, error.detail), counter.count
    return result, counter.count


ids = [f"pump_{n:03d}" for n in reversed(range(REFS))]
(context, evidence), statements = context_of(ADMIN, refs(ids))
check(statements <= STATEMENT_CEILING, f"{REFS} references cost {statements} statements")
check([item["object_id"] for item in context] == ids, "the context keeps the order of the references")
check(context[0] == {"object_type_id": "pump", "object_id": "pump_099", "properties": {"name": "Pump 99", "pressure": 99}}, context[0])
check([item["id"] for item in evidence] == ids and evidence[0]["updated_at"] == 99, evidence[0])
check(all(item["type"] == "ontology_object" for item in evidence), "evidence kinds")

(context, _), statements = context_of(ADMIN, refs(["pump_007", "pump_007"], fields=["name", "missing"]))
check([item["properties"] for item in context] == [{"name": "Pump 7", "missing": None}] * 2, context)
check(statements <= STATEMENT_CEILING, f"named fields cost {statements}")

(context, _), statements = context_of(SCOPED, refs(ids))
check(len(context) == REFS, f"a scoped viewer read {len(context)}")
check(statements <= STATEMENT_CEILING, f"a scoped viewer's {REFS} references cost {statements} statements")

# Refusals, and which reference refuses first.
result, _ = context_of(ADMIN, refs(["pump_001", "nowhere", "foreign_pump"]))
check(result == ("refused", 404, "ObjectInstance 'nowhere' not found"), result)
result, _ = context_of(ADMIN, refs(["pump_001", "crossed_pump", "nowhere"]))
check(result == ("refused", 409, "Object instance has an invalid cross-project type reference"), result)
result, _ = context_of(SCOPED, refs(["pump_001"]) + refs(["foreign_pump", "nowhere"], type_id="other_pump"))
check(result[:2] == ("refused", 403) and result[2]["project_id"] == "other", result)
result, _ = context_of(ADMIN, refs(["pump_001", "foreign_pump"], type_id="pump"))
check(result == ("refused", 409, "Ontology context object 'foreign_pump' has incompatible scope"), result)
result, _ = context_of(ADMIN, refs(["foreign_pump"], type_id="other_pump"))
check(result == ("refused", 409, "Ontology context object 'foreign_pump' has incompatible scope"), result)
result, _ = context_of(ADMIN, refs(["pump_001", "pump_002"], type_id="site"))
check(result == ("refused", 409, "Ontology context object 'pump_001' has incompatible scope"), result)
(context, evidence), statements = context_of(ADMIN, [])
check(context == [] and evidence == [], "no references")

print(f"gateway context bounds: {passed} checks passed")
