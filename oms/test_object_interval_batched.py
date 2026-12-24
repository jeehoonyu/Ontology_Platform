"""Batched interval closes give every event the same interval as closing one by one.

DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23 section 2, PLAN_MIDTERM_2026-12-24 P3.
The same sequence of writes runs twice, once as today (each write closes its predecessor's
interval at once) and once inside `batched_interval_closes`, in two projects of one
database. Every event's (version, valid_from, valid_to, transaction_time) must match. The
sequence covers the cases the design names: two updates of one object in one batch, an
out-of-order correction, an object created and updated inside the batch, a flush in the
middle, an object whose stored open interval lies between two of the batch's boundaries,
and a batch that fails part way and is committed anyway. Then the statement count for a
batch that updates 1,000 stored objects is fixed.

  python oms/test_object_interval_batched.py
"""
import os
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
if not os.environ.get("DATABASE_URL"):
    os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'interval_batched.db')}"
os.environ.setdefault("AUTH_MODE", "local")
os.environ.setdefault("APP_ENV", "test")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import event  # noqa: E402

from app import models, object_writes, ontology_runtime_v1  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402,F401  (registers every table on the shared Base)
from app.ontology_runtime_v1 import ObjectChangeEvent  # noqa: E402

models.Base.metadata.create_all(bind=engine)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


clock = {"now": 0}
ontology_runtime_v1._now = lambda: clock["now"]


def create(db, project, object_id, tier, at):
    clock["now"] = at
    object_writes.create_object(db, object_id=f"{project}_{object_id}", object_type_id=f"{project}_account", project_id=project,
                                properties={"tier": tier}, actor="t", event_type="ontology.object.created",
                                source_type="test", now=at, valid_from=at)


def update(db, project, object_id, tier, at, valid_from=None):
    clock["now"] = at
    object_writes.update_object(db, db.get(models.ObjectInstance, f"{project}_{object_id}"), properties={"tier": tier},
                                actor="t", event_type="ontology.object.updated", source_type="test", now=at,
                                valid_from=valid_from if valid_from is not None else at)


def scenario(project, batched):
    db = SessionLocal()
    db.add(models.ObjectType(id=f"{project}_account", display_name="Account", description="",
                             properties={"tier": {"type": "string"}}, project_id=project, created_at=0, updated_at=0))
    db.commit()
    # Stored history, committed before the batch.
    for name in ("a", "b", "c", "d", "e"):
        create(db, project, name, "silver", 1_000)
    db.commit()
    update(db, project, "b", "gold", 1_200, valid_from=2_000)   # b's open interval starts at 2,000
    update(db, project, "e", "gold", 1_300, valid_from=2_500)   # e's open interval starts at 2,500
    db.commit()
    # One unflushed write before the batch begins: it is pending when the batch indexes.
    update(db, project, "d", "bronze", 1_400)
    scope = ontology_runtime_v1.batched_interval_closes(db) if batched else nullcontext()
    with scope:
        update(db, project, "a", "gold", 3_000)                    # two updates of one object
        update(db, project, "a", "platinum", 3_100)
        update(db, project, "b", "bronze", 3_200, valid_from=1_500)  # correction older than the open interval
        create(db, project, "f", "silver", 3_300)                  # created and updated in the batch
        db.flush()                                                 # a flush in the middle
        update(db, project, "f", "gold", 3_400)
        update(db, project, "f", "platinum", 3_500)
        update(db, project, "c", "gold", 3_600)
        update(db, project, "d", "gold", 3_700)                    # closes the pending pre-batch write
        update(db, project, "e", "bronze", 2_200)                  # 2,200 < 2,500: leaves e's interval open
        update(db, project, "e", "platinum", 3_800)                # 3,800 closes it
        update(db, project, "b", "silver", 3_900)                  # closes both of b's open intervals
    db.commit()
    db.close()


def failing(project, batched):
    db = SessionLocal()
    db.add(models.ObjectType(id=f"{project}_account", display_name="Account", description="",
                             properties={"tier": {"type": "string"}}, project_id=project, created_at=0, updated_at=0))
    db.commit()
    for name in ("a", "b"):
        create(db, project, name, "silver", 1_000)
    db.commit()
    scope = ontology_runtime_v1.batched_interval_closes(db) if batched else nullcontext()
    try:
        with scope:
            update(db, project, "a", "gold", 2_000)
            update(db, project, "b", "gold", 2_100)
            raise ValueError("a record later in the batch is invalid")
    except ValueError:
        pass
    db.commit()   # a backfill records the failure and keeps what was written
    db.close()


def intervals(project):
    db = SessionLocal()
    rows = db.query(ObjectChangeEvent).filter(ObjectChangeEvent.project_id == project).all()
    result = sorted((row.object_id.split("_", 1)[1], row.object_version, row.valid_from, row.valid_to, row.transaction_time)
                    for row in rows)
    db.close()
    return result


scenario("plain", batched=False)
scenario("batch", batched=True)
plain, batch = intervals("plain"), intervals("batch")
check(len(plain) == 19, "the scenario writes 19 events", plain)
check(plain == batch, "P3: every event has the same interval with and without the batch", list(zip(plain, batch)))
by_key = {(row[0], row[1]): row for row in plain}
check(by_key[("a", 2)][3] == 3_100 and by_key[("a", 3)][3] is None, "a: the first batch update is closed by the second")
check(by_key[("b", 2)][3] == 3_900 and by_key[("b", 3)][3] == 3_900, "b: the correction and the interval it predates both close at 3,900")
check(by_key[("e", 2)][3] == 3_800 and by_key[("e", 3)][3] == 3_800, "e: the stored interval between the two boundaries closes at the second")
check(by_key[("d", 2)][3] == 3_700, "d: the write pending before the batch is closed by the batch")
check(sum(1 for row in plain if row[3] is None) == 6, "one open interval per object", plain)

failing("plainfail", batched=False)
failing("batchfail", batched=True)
check(intervals("plainfail") == intervals("batchfail"), "a failed batch that is committed keeps the closes made before the failure",
      (intervals("plainfail"), intervals("batchfail")))

# --- Statement count ---------------------------------------------------------------------------------

db = SessionLocal()
db.add(models.ObjectType(id="bulk_account", display_name="Account", description="",
                         properties={"tier": {"type": "string"}}, project_id="bulk", created_at=0, updated_at=0))
db.commit()
clock["now"] = 1_000
ids = [f"bulk_{index:04d}" for index in range(1_000)]
for object_id in ids:
    object_writes.create_object(db, object_id=object_id, object_type_id="bulk_account", project_id="bulk",
                                properties={"tier": "silver"}, actor="t", event_type="ontology.object.created",
                                source_type="test", now=1_000, valid_from=1_000)
db.commit()
statements = []


def count(conn, cursor, statement, parameters, context, executemany):
    if statement.lstrip().upper().startswith("UPDATE OBJECT_CHANGE_EVENTS"):
        statements.append(statement)


ontology_runtime_v1.prime_change_versions(db, "bulk", ids)
instances = {row.id: row for row in db.query(models.ObjectInstance).filter(models.ObjectInstance.project_id == "bulk").all()}
event.listen(engine, "before_cursor_execute", count)
clock["now"] = 2_000
with ontology_runtime_v1.batched_interval_closes(db):
    for object_id in ids:
        object_writes.update_object(db, instances[object_id], properties={"tier": "gold"}, actor="t",
                                    event_type="ontology.object.updated", source_type="test", now=2_000, valid_from=2_000)
db.flush()
event.remove(engine, "before_cursor_execute", count)
check(len(statements) <= 4, "P3: 1,000 updated objects close their intervals in at most 4 UPDATEs (250 objects each)", len(statements))
db.commit()
open_rows = db.query(ObjectChangeEvent).filter(ObjectChangeEvent.project_id == "bulk", ObjectChangeEvent.valid_to.is_(None)).count()
closed_rows = db.query(ObjectChangeEvent).filter(ObjectChangeEvent.project_id == "bulk", ObjectChangeEvent.valid_to == 2_000).count()
check(open_rows == 1_000 and closed_rows == 1_000, "and every first version is closed at 2,000, every second left open",
      (open_rows, closed_rows))
db.close()

print(f"object interval batched: {passed} checks passed")
