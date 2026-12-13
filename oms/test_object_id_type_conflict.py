"""A write naming one object type never updates an object of another type.

`hydrate_objects` (a pipeline's `map_to_ontology`) and `apply_action_mutations` (an
action's `object_mutations`) checked that an existing object with the id was in the same
project, but not that it was of the type being written. The object took the other type's
properties, validated against the other type's schema, and kept its own type. Pipeline
Builder already rejects the same row as OBJECT_ID_CONFLICT.

Run from the repository root:  python oms/test_object_id_type_conflict.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'id_type.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from app import models  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.runtime import apply_action_mutations, hydrate_objects  # noqa: E402

Base.metadata.create_all(bind=engine)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def refused(call, label):
    try:
        call()
    except ValueError as exc:
        check("another object type" in str(exc), f"{label}: {exc}")
    else:
        check(False, f"{label} should be refused")


with SessionLocal() as db:
    db.add_all([
        models.ObjectType(id="pump", project_id="plant", display_name="Pump", description=None, properties={"state": {"type": "string"}}, created_at=1, updated_at=1),
        models.ObjectType(id="person", project_id="plant", display_name="Person", description=None, properties={"name": {"type": "string"}}, created_at=1, updated_at=1),
    ])
    db.flush()
    db.add_all([
        models.ObjectInstance(id="p-1", project_id="plant", object_type_id="pump", properties={"state": "ok"}, lineage={}, created_at=1, updated_at=1),
        models.ObjectInstance(id="ada", project_id="plant", object_type_id="person", properties={"name": "Ada"}, lineage={}, created_at=1, updated_at=1),
    ])
    db.commit()

    common = {"pipeline_id": "pl", "run_id": "r1", "source_asset_id": "src"}
    step = {"operation": "map_to_ontology", "object_type_id": "pump", "object_id_field": "id", "property_map": {"state": "$state"}}
    hydrate_objects(db, [{"id": "p-1", "state": "worn"}], step, **common)
    db.flush()
    check(db.get(models.ObjectInstance, "p-1").properties.get("state") == "worn", "own pump updated")
    refused(lambda: hydrate_objects(db, [{"id": "ada", "state": "worn"}], step, **common), "pipeline onto a person")

    action = models.ActionType(id="wear", project_id="plant", display_name="Wear", description=None, parameters={}, rules={
        "object_mutations": [{"object_type_id": "pump", "object_id": "$target", "set": {"state": "worn"}}]})
    check(apply_action_mutations(db, action_type=action, parameters={"target": "p-1"}, actor="t") == ["p-1"], "own pump mutated")
    refused(lambda: apply_action_mutations(db, action_type=action, parameters={"target": "ada"}, actor="t"), "action onto a person")

    db.flush()
    ada = db.get(models.ObjectInstance, "ada")
    check(ada.object_type_id == "person" and ada.properties == {"name": "Ada"}, f"person untouched: {ada.properties}")

print(f"test_object_id_type_conflict: {passed} checks passed")
