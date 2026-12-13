"""An Autopilot kanban board counts every card but shows a page of each column.

`GET /autopilot/boards/{id}/kanban` loaded every object of the board's type as a full
entity and returned every one as a card. Each column now counts every object in it and
shows at most `cards` of them (default 100, at most 1000) in id order, with `truncated`
saying when it holds more, and the board reads the objects as columns in batches.
Measured as the high-water mark of the session's identity map, and checked for the
counts and cards the corpus implies.

Run from the repository root:  python oms/test_autopilot_kanban_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'autopilot_kanban_bounds.db')}"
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
STATES = ("Open", "In Progress", "Resolved", "Archived")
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



def state(index):
    # Most tickets are resolved; a few are archived, which the board has no column for.
    if index % 40 == 0:
        return "Archived"
    if index % 10 == 0:
        return "Open"
    return "In Progress" if index % 7 == 0 else "Resolved"


with SessionLocal() as db:
    db.add(models.ObjectType(id="ticket", project_id="default", display_name="Ticket", description="",
                             properties={"status": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"t_{index:05d}", "project_id": "default", "object_type_id": "ticket",
         "properties": {"status": state(index), "rank": index}, "lineage": {}, "created_at": 1, "updated_at": 1}
        for index in range(CORPUS)
    ])
    db.commit()

board = client.post("/autopilot/boards", json={"display_name": "Tickets", "object_type_id": "ticket",
                                               "state_property": "status", "columns": ["Open", "In Progress", "Resolved"]})
check(board.status_code in (200, 201), "the board is created", board.text[:300])
board_id = board.json()["id"]
expected = {name: [f"t_{index:05d}" for index in range(CORPUS) if state(index) == name] for name in STATES}


def kanban(**params):
    with IdentityMapWatch() as watch:
        response = client.get(f"/autopilot/boards/{board_id}/kanban", params=params)
    check(response.status_code == 200, f"the board answers for {params}", response.text[:300])
    check(watch.peak <= CEILING, f"the board held at most {CEILING} objects for {params}", watch.peak)
    return response.json()


default = kanban()
check(default["total"] == CORPUS, "the board counts every object", default["total"])
for column in default["columns"]:
    names = expected[column["state"]]
    check(column["count"] == len(names), f"{column['state']}: the column counts every card", column["count"])
    check([card["id"] for card in column["objects"]] == names[:100], f"{column['state']}: the first 100 cards in id order",
          [card["id"] for card in column["objects"]][:3])
    check(column["truncated"] == (len(names) > 100), f"{column['state']}: truncated says when more are held", column["truncated"])
unassigned = default["unassigned"]
check(unassigned["count"] == len(expected["Archived"]) and len(unassigned["objects"]) == min(100, len(expected["Archived"])),
      "archived tickets are counted and shown as unassigned", unassigned["count"])
check(all(card["state"] == "Archived" for card in unassigned["objects"]), "unassigned cards keep their state")

few = kanban(cards=3)
check(all(len(column["objects"]) == 3 and column["truncated"] for column in few["columns"]), "a smaller page shows three cards a column")
check(sum(column["count"] for column in few["columns"]) + few["unassigned"]["count"] == CORPUS, "the counts still cover every object")
counts_only = kanban(cards=0)
check(all(column["objects"] == [] for column in counts_only["columns"]), "a zero page returns counts alone")
check(counts_only["columns"] == [{**column, "objects": [], "truncated": column["count"] > 0} for column in default["columns"]],
      "counts are the same whatever the page size")
check(client.get(f"/autopilot/boards/{board_id}/kanban", params={"cards": 1001}).status_code == 422, "a page above 1000 is refused")
check(client.get(f"/autopilot/boards/{board_id}/kanban", params={"cards": -1}).status_code == 422, "a negative page is refused")

print(f"Autopilot kanban bounds verified: {passed} checks passed.")
