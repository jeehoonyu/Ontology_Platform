"""A Notepad render reads the objects and object types its blocks name in batches.

Rendering a document resolved each object reference block, and each block's object type,
with a read of its own, and a document may hold any number of blocks. Both renders now read
every named object and type 500 ids a query. Measured as the number of statements, and
checked against the values the corpus implies.

Run from the repository root:  python oms/test_notepad_reference_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'notepad_reference_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
REFERENCES = 800
METERS = 30
STATEMENT_CEILING = 60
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


with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": "default", "display_name": type_id, "description": None, "properties": {},
         "created_at": 1, "updated_at": 1}
        for type_id in ("pump", "meter")])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"pump_{n:04d}", "project_id": "default", "object_type_id": "pump",
         "properties": {"name": f"Pump {n}", "flow": n}, "created_at": 1, "updated_at": 1}
        for n in range(REFERENCES)] + [
        {"id": f"meter_{n:02d}", "project_id": "default", "object_type_id": "meter",
         "properties": {"reading": n}, "created_at": 1, "updated_at": 1}
        for n in range(METERS)])
    db.commit()

reference_ids = [f"pump_{n:04d}" for n in reversed(range(REFERENCES))]
BLOCKS = ([{"type": "heading", "content": "Pumps"}]
          + [{"type": "object_reference", "object_id": object_id} for object_id in reference_ids]
          + [{"type": "object_reference", "object_id": "ghost"}, {"type": "object_reference", "object_id": ""},
             {"type": "object_reference", "object_id": 7}, {"type": "object_reference"}]
          + [{"type": "metric", "object_type_id": "meter", "agg": agg, "field": "reading", "title": agg}
             for agg in ("count", "sum", "avg")] * 10
          + [{"type": "object_table", "object_type_id": type_id} for type_id in ("meter", "pump", "ghost_type")] * 5
          + [{"type": "text", "content": "Done"}])
created = client.post("/notepad/documents", json={"id": "plant", "title": "Plant", "blocks": BLOCKS})
check(created.status_code in (200, 201), "create the document", created.text[:300])

with StatementCount() as counter:
    response = client.get("/notepad/documents/plant/render")
check(response.status_code == 200, "render", response.text[:300])
check(counter.count <= STATEMENT_CEILING, f"rendering {len(BLOCKS)} blocks cost {counter.count} statements")
blocks = response.json()["blocks"]
check(len(blocks) == len(BLOCKS), f"{len(blocks)} blocks rendered")
references = [block for block in blocks if block["type"] == "object_reference"]
check([block["object_id"] for block in references[:REFERENCES]] == reference_ids, "references keep their order")
check(references[0] == {"type": "object_reference", "object_id": "pump_0799", "resolved": {"name": "Pump 799", "flow": 799},
                        "exists": True}, references[0])
check([block["exists"] for block in references[REFERENCES:]] == [False] * 4, references[REFERENCES:])
check(all(block["resolved"] is None for block in references[REFERENCES:]), references[REFERENCES:])
metrics = [block for block in blocks if block["type"] == "metric"]
check([block["value"] for block in metrics[:3]] == [METERS, sum(range(METERS)), sum(range(METERS)) / METERS], metrics[:3])
tables = [block for block in blocks if block["type"] == "object_table"]
check([block["row_count"] for block in tables[:3]] == [METERS, REFERENCES, 0], tables[:3])
check(tables[0]["sample_ids"] == [f"meter_{n:02d}" for n in range(5)] or len(tables[0]["sample_ids"]) == 5, tables[0])

with StatementCount() as counter:
    response = client.post("/notepad/documents/plant/render-full", json={"context": {}})
check(response.status_code == 200, "render in full", response.text[:300])
check(counter.count <= STATEMENT_CEILING, f"rendering {len(BLOCKS)} blocks in full cost {counter.count} statements")
full = response.json()["blocks"]
references = [block for block in full if block["type"] == "object_reference"]
check([block["object_id"] for block in references[:REFERENCES]] == reference_ids, "full references keep their order")
check(references[1]["resolved"] == {"name": "Pump 798", "flow": 798} and references[1]["exists"], references[1])
check([block["exists"] for block in references[REFERENCES:]] == [False] * 4, references[REFERENCES:])
metrics = [block for block in full if block["type"] == "metric"]
check([block["value"] for block in metrics[:3]] == [METERS, sum(range(METERS)), sum(range(METERS)) / METERS], metrics[:3])
tables = [block for block in full if block["type"] == "object_table"]
check([block["row_count"] for block in tables[:3]] == [METERS, REFERENCES, 0], tables[:3])
markdown = response.json()["markdown_export"]
check("- **pump_0799**: {'name': 'Pump 799', 'flow': 799}" in markdown and markdown.startswith("# Plant"), markdown[:200])

print(f"notepad reference bounds: {passed} checks passed")
