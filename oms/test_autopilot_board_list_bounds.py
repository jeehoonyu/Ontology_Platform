"""Listing Autopilot boards reads their object types in a few queries, not one per board.

`GET /autopilot/boards` shows the boards whose object type is in a project the caller can see.
It found each board's project by reading the board's object type, whole, one query per type,
so a list of boards over many types cost as many queries. It now reads the id, project and
properties of all the boards' types in batches and works out each project from those. Measured
as the number of statements and the high-water mark of the session's identity map, and checked
against the boards worked out here, for an administrator and for a caller who sees one project.

Run from the repository root:  python oms/test_autopilot_board_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'autopilot_board_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.autopilot_ops import ApBoard  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
TYPES = 600
CEILING = 3_100
STATEMENT_CEILING = 10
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


ok_projects = ("alpha", "beta")
client.post("/tenancy/organizations", json={"id": "board-org", "display_name": "Board Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "board-org", "display_name": project_id})


def type_project(index):
    # A third of the types record their project only in the generator's manager blob.
    if index % 3 == 0:
        return "default", {"__manager": {"project_id": ok_projects[index % 2]}}
    return ok_projects[index % 2], {}


with SessionLocal() as db:
    rows = []
    for index in range(TYPES):
        column, extra = type_project(index)
        rows.append({"id": f"type_{index:04d}", "project_id": column, "display_name": f"Type {index}", "description": "",
                     "properties": {"status": {"type": "string"}, "padding": "x" * 60, **extra},
                     "created_at": 1, "updated_at": 1})
    db.execute(models.ObjectType.__table__.insert(), rows)
    # Boards over every type, and some over a type that no longer exists.
    db.execute(ApBoard.__table__.insert(), [{
        "id": f"board_{index:05d}", "display_name": f"Board {index}",
        "object_type_id": f"type_{index % TYPES:04d}" if index % 50 else f"missing_{index}",
        "state_property": "status", "columns": ["open", "done"], "created_at": index,
    } for index in range(CORPUS)])
    db.commit()


def board_project(index):
    if index % 50 == 0:
        return None
    column, extra = type_project(index % TYPES)
    return extra.get("__manager", {}).get("project_id") or column


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/autopilot/boards")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not one per type",
          statements.count)
    return [row["id"] for row in response.json()]


shown = listing("administrator")
check(shown == [f"board_{index:05d}" for index in range(CORPUS) if board_project(index) is not None],
      "an administrator sees every board whose type exists, in stored order", len(shown))

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="board-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
expected = [f"board_{index:05d}" for index in range(CORPUS) if board_project(index) == "alpha"]
check(shown == expected, "a one-project caller sees only that project's boards, manager-recorded ones included", len(shown))
check(any(type_project(int(board[-5:]) % TYPES)[0] == "default" for board in shown),
      "boards over a type whose project is only in its manager blob are among them")

print(f"Autopilot board list bounds verified: {passed} checks passed.")
