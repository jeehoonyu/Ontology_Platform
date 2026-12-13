"""A primary-key check asks the database for the value instead of reading the whole type.

`POST /objects` with a profile primary key, and `validate-primary-key`, loaded every
object of the type and compared in Python, so each create read the whole type and a bulk
load grew with the square of its size. `object_writes.holding_value` now narrows the rows
in SQL for a string or integer value and still compares in Python, so the answers are the
ones the full scan gave: `5` and `"5"` are different values, and so are `True` and `1`.

Run from the repository root:  python oms/test_primary_key_lookup.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'primary_key_lookup.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from sqlalchemy import event  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import models, object_writes, ontology_core  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


VALUES = ["A-1", "a-1", 5, "5", 7.5, True, 1, None, "ünïcode", 'quo"te', -3, 12345678901234]

with SessionLocal() as db:
    db.add(models.ObjectType(id="part", project_id="default", display_name="Part", description="",
                             properties={"code": {"type": "string"}}, created_at=1, updated_at=1))
    db.add(models.ObjectType(id="widget", project_id="default", display_name="Widget", description="",
                             properties={"code": {"type": "string"}}, created_at=1, updated_at=1))
    db.add(ontology_core.ObjectTypeProfile(object_type_id="part", api_name="part", primary_key="code",
                                           title_key="code", properties={}, created_at=1, updated_at=1))
    for index, value in enumerate(VALUES):
        db.add(models.ObjectInstance(id=f"p{index}", project_id="default", object_type_id="part",
                                     properties={"code": value}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="other", project_id="default", object_type_id="widget",
                                 properties={"code": "A-1"}, created_at=1, updated_at=1))
    db.commit()

    def full_scan(value):
        return sorted(row.id for row in db.query(models.ObjectInstance)
                      .filter(models.ObjectInstance.object_type_id == "part").all()
                      if (row.properties or {}).get("code") == value)

    for probe in VALUES + ["missing", 99, 0, False, "7.5"]:
        found = sorted(row.id for row in object_writes.holding_value(db, "part", "code", probe))
        check(found == full_scan(probe), f"holding {probe!r} matches the full scan", (found, full_scan(probe)))

    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    rows = object_writes.holding_value(db, "part", "code", "A-1")
    event.remove(engine, "before_cursor_execute", record)
    check([row.id for row in rows] == ["p0"], "a string is found", rows)
    check(any("json_extract" in s.lower() for s in statements), "and narrowed in SQL", statements)

response = client.post("/objects", json={"id": "dup", "project_id": "default", "object_type_id": "part",
                                         "properties": {"code": "A-1"}})
check(response.status_code == 409, "creating a taken code is refused", response.text)
response = client.post("/objects", json={"id": "fresh", "project_id": "default", "object_type_id": "part",
                                         "properties": {"code": "A-2"}})
check(response.status_code == 200, "a free code is created", response.text)
response = client.post("/objects", json={"id": "int-dup", "project_id": "default", "object_type_id": "part",
                                         "properties": {"code": 5}})
check(response.status_code == 409, "an integer already held is refused", response.text)
seen = client.post("/ontology/object-types/part/validate-primary-key", json={"properties": {"code": "5"}}).json()
check(seen["conflicting_object_ids"] == ["p3"], "the string 5 matches only the string", seen)

print(f"primary key lookup: {passed} checks passed")
