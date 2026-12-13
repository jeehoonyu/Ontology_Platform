"""Saving a sheet's cells reads and reloads them in batches.

`PUT /fusion/sheets/{sheet_id}/cells` looked up each cell in its own query and then refreshed
each saved cell in another, two statements per cell for up to 10,000 cells a request. It now
checks every ref first, reads the sheet's existing cells at those refs in batches of 500,
updates or creates each one, and reloads the saved cells in batches of 500. A ref named twice
writes one cell: before, a new ref named twice made two cells at the same ref, because the
session does not flush before the second lookup. An invalid ref still refuses the whole
request with nothing saved.
Measured as the number of statements, and checked against the cells worked out here.

Run from the repository root:  python oms/test_fusion_cells_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'fusion_cells_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.fusion_ops import FusCell  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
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




def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:400]}")
    return response.json() if response.content else {}


wb = ok(client.post("/fusion/workbooks", json={"display_name": "Bounds book"}), "workbook")
sheet = ok(client.post("/fusion/sheets", json={"workbook_id": wb["id"], "name": "Big"}), "sheet")["id"]
other = ok(client.post("/fusion/sheets", json={"workbook_id": wb["id"], "name": "Other"}), "other sheet")["id"]

# CORPUS cells already on the sheet (A1..A3000), and the same refs on another sheet, which a
# save on this sheet must not touch.
with SessionLocal() as db:
    rows = []
    for sheet_id, tag in ((sheet, "old"), (other, "keep")):
        rows += [{"id": f"{tag}_{i:05d}", "sheet_id": sheet_id, "ref": f"A{i}", "raw": f"{tag}{i}",
                  "created_at": 1, "updated_at": 1} for i in range(1, CORPUS + 1)]
    db.execute(FusCell.__table__.insert(), rows)
    db.commit()

# Update A1..A1500, create B1..B1500, and name A7 and B7 twice: the later raw wins.
half = CORPUS // 2
specs = [{"ref": f"A{i}", "raw": f"new{i}"} for i in range(1, half + 1)]
specs += [{"ref": f"b{i}", "raw": f"={i}+1"} for i in range(1, half + 1)]
specs += [{"ref": "A7", "raw": "again"}, {"ref": "B7", "raw": "twice"}]
expected = {f"A{i}": f"old{i}" for i in range(1, CORPUS + 1)}
expected.update({s["ref"].upper(): s["raw"] for s in specs})

with StatementCount() as statements, IdentityMapWatch() as watch:
    out = ok(client.put(f"/fusion/sheets/{sheet}/cells", json={"cells": specs}), "save cells")
check(statements.count <= STATEMENT_CEILING, "statements for one save", statements.count)
check(watch.peak <= 2 * CEILING, "identity map peak for one save", watch.peak)
check(len(out) == len(specs), "one row out per cell named", len(out))
check([c["ref"] for c in out] == [s["ref"].upper() for s in specs], "rows out in request order")
check(all(c["sheet_id"] == sheet for c in out), "rows out on the sheet")
for c in out:
    check(c["raw"] == expected[c["ref"]], f"row out {c['ref']}", c)
check(out[6]["id"] == out[2 * half]["id"] == "old_00007", "A7 named twice updates the stored cell", out[6])
check(out[half + 6]["id"] == out[2 * half + 1]["id"], "B7 named twice writes one cell")

with SessionLocal() as db:
    stored = {(c.sheet_id, c.ref): c.raw for c in db.query(FusCell).all()}
check(len(stored) == 2 * CORPUS + half, "cells stored", len(stored))
check(len([1 for (s, _r) in stored if s == sheet]) == CORPUS + half, "one cell per ref on the sheet")
for ref, raw in expected.items():
    check(stored[(sheet, ref)] == raw, f"stored {ref}", stored.get((sheet, ref)))
for i in range(1, CORPUS + 1):
    check(stored[(other, f"A{i}")] == f"keep{i}", f"other sheet A{i} untouched")

# An invalid ref anywhere refuses the request, and nothing in it is saved.
bad = [{"ref": "A1", "raw": "never"}, {"ref": "not a ref", "raw": "x"}, {"ref": "C1", "raw": "never"}]
ok(client.put(f"/fusion/sheets/{sheet}/cells", json={"cells": bad}), "invalid ref refused", 422)
with SessionLocal() as db:
    check(db.query(FusCell).filter(FusCell.sheet_id == sheet, FusCell.ref == "A1").one().raw == "new1",
          "refused save left A1")
    check(db.query(FusCell).filter(FusCell.sheet_id == sheet, FusCell.ref == "C1").count() == 0,
          "refused save made no C1")

# A small save still works and reads back.
small = ok(client.put(f"/fusion/sheets/{sheet}/cells", json={"cells": [{"ref": "C1", "raw": "7"}]}), "small save")
check(len(small) == 1 and small[0]["raw"] == "7" and small[0]["ref"] == "C1", "small save row", small)
ok(client.put(f"/fusion/sheets/no_such_sheet/cells", json={"cells": [{"ref": "A1", "raw": "1"}]}),
   "missing sheet", 404)

print(f"FUSION CELLS BOUNDS verified: {passed} checks, {statements.count} statements for {len(specs)} cells.")
