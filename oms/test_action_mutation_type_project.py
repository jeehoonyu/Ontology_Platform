"""An action's object mutations write only into the action's own project.

`runtime.apply_action_mutations` is where approved actions, automations, Workshop, Slate
and logic functions apply an action's `object_mutations`. It wrote each object into the
project of the named object type, so an action whose rules named another project's type
created and changed objects there. `POST /action-types` refuses such a rule, but rules
also arrive by package install, version restore and the ontology generator.

Run from the repository root:  python oms/test_action_mutation_type_project.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'mutation_type.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from app import models  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.runtime import apply_action_mutations  # noqa: E402

Base.metadata.create_all(bind=engine)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


props = {"state": {"type": "string"}}
with SessionLocal() as db:
    db.add_all([
        models.ObjectType(id="alpha-case", project_id="alpha", display_name="A", description=None, properties=props, created_at=1, updated_at=1),
        models.ObjectType(id="beta-case", project_id="beta", display_name="B", description=None, properties=props, created_at=1, updated_at=1),
        models.ObjectType(id="beta-managed", project_id="default", display_name="M", description=None, properties={**props, "__manager": {"project_id": "beta"}}, created_at=1, updated_at=1),
        models.ObjectType(id="alpha-managed", project_id="default", display_name="AM", description=None, properties={**props, "__manager": {"project_id": "alpha"}}, created_at=1, updated_at=1),
    ])
    db.flush()
    db.add_all([
        models.ObjectInstance(id="beta-1", project_id="beta", object_type_id="beta-case", properties={"state": "open"}, lineage={}, created_at=1, updated_at=1),
        models.ObjectInstance(id="am-1", project_id="default", object_type_id="alpha-managed", properties={"state": "open"}, lineage={}, created_at=1, updated_at=1),
    ])
    db.commit()

    def action(type_id, object_id, create=False):
        return models.ActionType(id=f"act-{type_id}-{object_id}", project_id="alpha", display_name="x", description=None, parameters={}, rules={
            "object_mutations": [{"object_type_id": type_id, "object_id": object_id, "set": {"state": "closed"}, "create_if_missing": create}],
        })

    # Own type: creates in alpha.
    ids = apply_action_mutations(db, action_type=action("alpha-case", "alpha-new", True), parameters={}, actor="tester")
    check(ids == ["alpha-new"], f"own type applied: {ids}")
    db.flush()
    check(db.get(models.ObjectInstance, "alpha-new").project_id == "alpha", "created in alpha")
    # A type that records alpha only in __manager is alpha's too.
    ids = apply_action_mutations(db, action_type=action("alpha-managed", "am-1"), parameters={}, actor="tester")
    check(ids == ["am-1"], "managed own type applied")

    # Another project's type, by column or by __manager: refused, nothing written.
    for type_id, object_id, create in (("beta-case", "beta-1", False), ("beta-case", "planted", True), ("beta-managed", "planted-m", True)):
        try:
            apply_action_mutations(db, action_type=action(type_id, object_id, create), parameters={}, actor="tester")
        except ValueError as exc:
            check("another project" in str(exc), f"{type_id}/{object_id} refused: {exc}")
        else:
            check(False, f"{type_id}/{object_id} should be refused")
    db.flush()
    check(db.get(models.ObjectInstance, "beta-1").properties["state"] == "open", "beta's object unchanged")
    check(db.get(models.ObjectInstance, "planted") is None and db.get(models.ObjectInstance, "planted-m") is None, "nothing planted in beta")

print(f"test_action_mutation_type_project: {passed} checks passed")
