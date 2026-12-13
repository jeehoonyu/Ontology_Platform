"""A link's cardinality is checked with two small SQL questions, not every link of its type.

Creating a link, through `POST /links` or a pipeline's link hydration, checked a
MANY_TO_ONE, ONE_TO_MANY or ONE_TO_ONE type by loading every link of that type as a full
entity, so each create cost the whole type and hydrating N links cost N times that. It now
asks SQL whether one link of the type already holds the source, or the target. Measured as
the high-water mark of the session's identity map and the number of statements, and
checked against the old rule worked out here.

Run from the repository root:  python oms/test_link_cardinality_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'link_cardinality_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 50
STATEMENT_CEILING = 30
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False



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


from app.runtime import validate_link_instance_candidate  # noqa: E402

CARDINALITIES = {"one_one": "ONE_TO_ONE", "many_one": "MANY_TO_ONE", "one_many": "ONE_TO_MANY",
                 "many_many": "MANY_TO_MANY"}
objects = [f"o_{index}" for index in range(CORPUS + 20)]
links = []
for type_id in CARDINALITIES:
    for index in range(CORPUS):
        links.append((f"{type_id}_{index}", type_id, f"o_{index}", f"o_{index + 1}"))

with SessionLocal() as db:
    db.add(models.ObjectType(id="node", project_id="default", display_name="node", description="",
                             properties={}, created_at=0, updated_at=0))
    for type_id, cardinality in CARDINALITIES.items():
        db.add(models.LinkType(id=type_id, project_id="default", display_name=type_id, description="",
                               source_object_type_id="node", target_object_type_id="node", cardinality=cardinality))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": "node", "properties": {},
         "lineage": {}, "created_at": 1, "updated_at": 1}
        for object_id in objects
    ])
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": link_id, "project_id": "default", "link_type_id": type_id, "source_object_id": source,
         "target_object_id": target, "properties": {}, "created_at": 1}
        for link_id, type_id, source, target in links
    ])
    db.commit()


def old_errors(type_id, source, target, exclude=None):
    """The old rule over every link of the type."""
    cardinality = CARDINALITIES[type_id]
    existing = [item for item in links if item[1] == type_id and item[0] != exclude]
    errors = []
    if cardinality in {"ONE_TO_ONE", "MANY_TO_ONE"} and any(item[2] == source for item in existing):
        errors.append(f"Cardinality {cardinality} allows at most one target for source '{source}'")
    if cardinality in {"ONE_TO_ONE", "ONE_TO_MANY"} and any(item[3] == target for item in existing):
        errors.append(f"Cardinality {cardinality} allows at most one source for target '{target}'")
    return errors


CASES = [
    ("one_one", "o_5", "o_2000"),      # source taken
    ("one_one", "o_3010", "o_6"),      # target taken
    ("one_one", "o_5", "o_6"),         # both taken
    ("one_one", "o_3005", "o_3006"),   # both free
    ("many_one", "o_5", "o_3006"),     # source taken
    ("many_one", "o_3007", "o_6"),     # a second source for a target is fine
    ("one_many", "o_5", "o_3008"),     # a second target for a source is fine
    ("one_many", "o_3009", "o_6"),     # target taken
    ("many_many", "o_5", "o_6"),       # anything goes
]
for type_id, source, target in CASES:
    label = f"{type_id} {source} to {target}"
    expected = old_errors(type_id, source, target)
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post("/links", json={"id": f"new_{type_id}_{source}_{target}", "link_type_id": type_id,
                                               "source_object_id": source, "target_object_id": target})
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not every link of the type", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    if expected:
        check(response.status_code == 422, f"{label}: refused", response.text[:300])
        check(response.json()["detail"] == expected, f"{label}: with the old reasons", response.json())
    else:
        check(response.status_code == 200, f"{label}: created", response.text[:300])
        links.append((f"new_{type_id}_{source}_{target}", type_id, source, target))

with SessionLocal() as db:
    one_one = db.get(models.LinkType, "one_one")
    for source, target, exclude in (("o_5", "o_6", "one_one_5"), ("o_5", "o_6", "one_one_4"), ("o_5", "o_6", None)):
        with IdentityMapWatch() as watch:
            errors = validate_link_instance_candidate(
                db, link_type=one_one, source=db.get(models.ObjectInstance, source),
                target=db.get(models.ObjectInstance, target), exclude_link_id=exclude)
        label = f"one_one {source} to {target} leaving out {exclude}"
        check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
        check(errors == old_errors("one_one", source, target, exclude), f"{label}: the old reasons", errors)

print(f"Link cardinality bounds verified: {passed} checks passed.")
