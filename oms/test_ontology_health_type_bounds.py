"""An ontology health run looks up each type's profile, view and policy in batches.

`POST /ontology/health/run` read, for every object type, its profile, whether it has an
object view and whether an active policy names it, three queries per type and a fourth for
the schema coverage, and it read both ends of every link type one query at a time. It now
reads those in batches of 500 ids. Each type's objects were then streamed with a statement
of their own, one per type; since K10 of GOAL_CONTINUOUS every type's objects come from one
statement ordered by type, so a run's statement count no longer grows with the number of types. Measured as the number of statements and the high-water
mark of the session's identity map, and checked against the findings the corpus implies.

Run from the repository root:  python oms/test_ontology_health_type_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_health_type_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
import sqlite3  # noqa: E402
from app import models  # noqa: E402
from app.object_views_ops import OvView  # noqa: E402
from app.ontology_core import ObjectTypeProfile  # noqa: E402
from app.platform_core import PolicyRule  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
TYPES = 1_000
LINKS = 200
CEILING = TYPES + LINKS + 100
STATEMENT_CEILING = 60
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


def has_profile(index):
    return index % 2 == 0


def schema_empty(index):
    # A type with no profile whose own properties hold only the generator's blob.
    return not has_profile(index) and index % 7 == 1


with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [{
        "id": f"type_{index:04d}", "project_id": "default", "display_name": f"Type {index}", "description": "",
        "properties": {"__manager": {"project_id": "default"}, **({} if schema_empty(index) else {"code": {"type": "string"}})},
        "created_at": 1, "updated_at": 1,
    } for index in range(TYPES)])
    db.execute(ObjectTypeProfile.__table__.insert(), [{
        "object_type_id": f"type_{index:04d}", "api_name": f"Type{index}",
        "primary_key": "code" if index % 4 == 0 else None, "title_key": "code" if index % 8 == 0 else None,
        "groups": [], "properties": {"code": {"type": "string"}, "padding": {"type": "string"}},
        "created_at": 1, "updated_at": 1,
    } for index in range(TYPES) if has_profile(index)])
    db.execute(OvView.__table__.insert(), [{
        "id": f"view_{index:04d}", "object_type_id": f"type_{index:04d}", "form_factor": "full", "panel_config": {},
        "auto_publish": True, "created_at": 1, "updated_at": 1,
    } for index in range(TYPES) if index % 3 == 0])
    # An active policy for every fifth type, and an inactive one, which does not count, for the next.
    db.execute(PolicyRule.__table__.insert(), [{
        "id": f"rule_{index:04d}", "display_name": f"Rule {index}", "object_type_id": f"type_{index:04d}",
        "active": index % 5 == 0, "condition": {}, "mask_properties": [], "row_filter": {}, "approval": {},
        "created_at": 1, "updated_at": 1,
    } for index in range(TYPES) if index % 5 in (0, 1)])
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"object_{index:04d}", "project_id": "default", "object_type_id": f"type_{index:04d}",
        "properties": {"code": f"c{index}"}, "source_asset_id": "ds", "materialization_id": None, "is_active": True,
        "retired_at": None, "lineage": {}, "created_at": 2_000_000_000, "updated_at": 2_000_000_000,
    } for index in range(TYPES)])
    db.commit()

# Every tenth link type names a type that no longer exists. The schema's foreign key forbids
# that, so those rows are written with the key checks off, as a legacy database holds them.
raw = sqlite3.connect(os.environ["DATABASE_URL"].removeprefix("sqlite:///"))
raw.execute("PRAGMA foreign_keys=OFF")
raw.executemany(
    "INSERT INTO link_types (id, project_id, display_name, source_object_type_id, target_object_type_id, cardinality) "
    "VALUES (?, 'default', ?, ?, ?, 'MANY_TO_MANY')",
    [(f"link_{index:03d}", f"Link {index}", f"type_{index:04d}",
      f"gone_{index}" if index % 10 == 0 else f"type_{index + 1:04d}") for index in range(LINKS)])
raw.commit()
raw.close()

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.post("/ontology/health/run", json={"project_id": "default"})
check(response.status_code == 200, "the run answers", response.text[:300])
check(watch.peak <= CEILING, f"the run held at most {CEILING} rows", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements, not one per type", statements.count)
run = response.json()


def flagged(code):
    return sorted(item["resource_id"] for item in run["findings"] if item["code"] == code)


def types(rule):
    return sorted(f"type_{index:04d}" for index in range(TYPES) if rule(index))


check(flagged("MISSING_OBJECT_VIEW") == types(lambda i: i % 3), "a type without an object view is flagged, and only one")
check(flagged("MISSING_POLICY_COVERAGE") == types(lambda i: i % 5),
      "a type without an active policy is flagged; an inactive policy does not cover it")
check(flagged("MISSING_PRIMARY_KEY") == types(lambda i: i % 4), "a type whose profile names no primary key is flagged")
check(flagged("MISSING_TITLE_KEY") == types(lambda i: i % 8), "a type whose profile names no title key is flagged")
check(flagged("EMPTY_SCHEMA") == types(schema_empty), "a type with no visible properties is flagged, its blob not counted")
check(flagged("BROKEN_LINK_TYPE") == sorted(f"link_{index:03d}" for index in range(LINKS) if index % 10 == 0),
      "a link type naming a missing type is flagged")
empty = sum(1 for index in range(TYPES) if schema_empty(index))
check(run["metrics"]["schema_coverage"] == round((TYPES - empty) / TYPES, 4), "schema coverage counts the types with properties",
      run["metrics"])
check(run["metrics"]["object_types"] == TYPES and run["metrics"]["link_types"] == LINKS, "every type and link type is counted",
      run["metrics"])

print(f"Ontology health type bounds verified: {passed} checks passed.")
