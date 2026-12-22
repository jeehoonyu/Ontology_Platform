"""A Notepad document's object blocks count and fold in SQL instead of loading the type.

Rendering a document with an object table or a metric block loaded every object of the
block's type as a full entity, to report a row count, five sample ids or one sum or
average. The blocks now count in SQL, take the five ids with a limit and fold a sum or
average over a stream of property maps. Measured as the high-water mark of the session's
identity map, which does not vary with the host, and checked for the values the corpus
implies.

Run from the repository root:  python oms/test_notepad_block_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'notepad_block_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 100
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



with SessionLocal() as db:
    db.add(models.ObjectType(id="meter", project_id="default", display_name="Meter", description="",
                             properties={"reading": {"type": "number"}}, created_at=0, updated_at=0))
    db.add(models.ObjectType(id="blank", project_id="default", display_name="Blank", description="",
                             properties={"reading": {"type": "number"}}, created_at=0, updated_at=0))
    db.commit()
    rows = []
    for index in range(CORPUS):
        # Every fourth reading is text, and every seventh object has none.
        properties = {} if index % 7 == 0 else {"reading": "n/a" if index % 4 == 0 else index}
        rows.append({"id": f"meter_{index:05d}", "project_id": "default", "object_type_id": "meter",
                     "properties": properties, "lineage": {}, "created_at": 1, "updated_at": 1})
    db.execute(models.ObjectInstance.__table__.insert(), rows)
    db.commit()

numbers = [index for index in range(CORPUS) if index % 7 and index % 4]
BLOCKS = [
    {"type": "object_table", "object_type_id": "meter"},
    {"type": "metric", "object_type_id": "meter", "agg": "count"},
    {"type": "metric", "object_type_id": "meter", "agg": "sum", "field": "reading"},
    {"type": "metric", "object_type_id": "meter", "agg": "avg", "field": "reading"},
    {"type": "metric", "object_type_id": "meter", "agg": "sum"},
    {"type": "metric", "object_type_id": "blank", "agg": "avg", "field": "reading"},
    {"type": "object_table", "object_type_id": "blank"},
    {"type": "object_table", "object_type_id": "missing"},
    {"type": "metric", "object_type_id": "missing", "agg": "count"},
]
created = client.post("/notepad/documents", json={"id": "meters", "title": "Meters", "blocks": BLOCKS})
check(created.status_code == 201, "the document is created", created.text[:300])

with IdentityMapWatch() as watch:
    response = client.get("/notepad/documents/meters/render")
check(response.status_code == 200, "the document renders", response.text[:300])
check(watch.peak < CEILING, f"rendering holds fewer than {CEILING} objects at once", watch.peak)
blocks = response.json()["blocks"]

table = blocks[0]
check(table["row_count"] == CORPUS, "the object table counts every object", table)
check(len(table["sample_ids"]) == 5, "the object table shows five sample ids", table)
check(all(sample.startswith("meter_") for sample in table["sample_ids"]), "the samples are the type's objects", table)
check(len(set(table["sample_ids"])) == 5, "the samples are distinct", table)
check(blocks[1]["value"] == CORPUS, "a count metric counts every object", blocks[1])
check(blocks[2]["value"] == sum(numbers), "a sum metric adds only numeric readings", blocks[2])
check(abs(blocks[3]["value"] - sum(numbers) / len(numbers)) < 1e-9, "an average metric averages only numeric readings", blocks[3])
check(blocks[4]["value"] == 0, "a sum metric with no field is zero", blocks[4])
check(blocks[5]["value"] == 0, "an average over an empty type is zero", blocks[5])
check(blocks[6]["row_count"] == 0 and blocks[6]["sample_ids"] == [], "an empty type's table is empty", blocks[6])
check(blocks[7]["row_count"] == 0 and blocks[7]["sample_ids"] == [], "an unknown type's table is empty", blocks[7])
check(blocks[8]["value"] == 0, "an unknown type's count is zero", blocks[8])

# Counts and sample ids are read once for all blocks (K10 of GOAL_CONTINUOUS): a document of
# 40 table and count blocks over 20 types reads them in two statements, not 60.
from sqlalchemy import event as sa_event  # noqa: E402
from app.database import engine  # noqa: E402

with SessionLocal() as db:
    for index in range(20):
        db.add(models.ObjectType(id=f"gauge_{index:02d}", project_id="default", display_name=f"Gauge {index}", description="",
                                 properties={"reading": {"type": "number"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"gauge_{index:02d}_{row}", "project_id": "default", "object_type_id": f"gauge_{index:02d}",
         "properties": {"reading": row}, "lineage": {}, "created_at": 1, "updated_at": 1}
        for index in range(20) for row in range(index + 1)])
    db.commit()
MANY = [block for index in range(20) for block in (
    {"type": "object_table", "object_type_id": f"gauge_{index:02d}"},
    {"type": "metric", "object_type_id": f"gauge_{index:02d}", "agg": "count"})]
check(client.post("/notepad/documents", json={"id": "gauges", "title": "Gauges", "blocks": MANY}).status_code == 201,
      "a document of many blocks is created")
shapes = []
listener = lambda conn, cursor, statement, *rest: shapes.append(statement)  # noqa: E731
sa_event.listen(engine, "before_cursor_execute", listener)
response = client.get("/notepad/documents/gauges/render")
sa_event.remove(engine, "before_cursor_execute", listener)
check(response.status_code == 200, "the document renders")
many = response.json()["blocks"]
check(all(many[2 * index]["row_count"] == index + 1 and many[2 * index + 1]["value"] == index + 1 for index in range(20)),
      "each type is counted on its own", [block.get("row_count", block.get("value")) for block in many])
check(all(many[2 * index]["sample_ids"] == sorted(f"gauge_{index:02d}_{row}" for row in range(index + 1))[:5] for index in range(20)),
      "each table shows its own type's first five ids")
from collections import Counter  # noqa: E402
worst = Counter(shapes).most_common(1)[0][1]
check(worst <= 2, "no statement shape runs once per block", Counter(shapes).most_common(2))

print(f"Notepad block bounds verified: {passed} checks passed.")
