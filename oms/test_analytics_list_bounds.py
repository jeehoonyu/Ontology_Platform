"""Listing Quiver analyses and Fusion workbooks reads their object types in a few queries.

`GET /analytics/quiver` and `GET /analytics/fusion` show the analyses and workbooks whose object
type exists in a project the caller can see. Each found its rows' projects by reading each
row's object type, whole, one query per type. They now read the id, project and properties of
all the rows' types in batches and work out each project from those. Measured as the number
of statements and the high-water mark of the session's identity map, and checked against the
rows worked out here, for an administrator and for a caller who sees one project.

Run from the repository root:  python oms/test_analytics_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'analytics_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.analytics import FusionWorkbook, QuiverAnalysis  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
TYPES = CORPUS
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
client.post("/tenancy/organizations", json={"id": "analytics-org", "display_name": "Analytics Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "analytics-org", "display_name": project_id})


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
    # An analysis and a workbook over every type, and some over a type that no longer exists.
    for model, extra in ((QuiverAnalysis, {"time_field": "t", "value_field": "v"}),
                         (FusionWorkbook, {"cells": {"A1": "x" * 60}, "updated_at": 0})):
        db.execute(model.__table__.insert(), [{
            "id": f"row_{index:05d}", "display_name": f"Row {index}",
            "object_type_id": f"type_{index % TYPES:04d}" if index % 50 else f"missing_{index}",
            "created_at": index, **{**extra, **({"updated_at": index} if "updated_at" in extra else {})},
        } for index in range(CORPUS)])
    db.commit()


def row_project(index):
    if index % 50 == 0:
        return None
    column, extra = type_project(index % TYPES)
    return extra.get("__manager", {}).get("project_id") or column


def listing(path, label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get(path)
    check(response.status_code == 200, f"{path} {label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{path} {label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{path} {label}: at most {STATEMENT_CEILING} statements, not one per type",
          statements.count)
    return [row["id"] for row in response.json()]


newest_first = [f"row_{index:05d}" for index in reversed(range(CORPUS))]
ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="analytics-org", project_ids=["alpha"])
for path in ("/analytics/quiver", "/analytics/fusion"):
    shown = listing(path, "administrator")
    check(shown == [row for row in newest_first if row_project(int(row[-5:])) is not None],
          f"{path}: an administrator sees every row whose type exists, newest first", len(shown))
    app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
    try:
        shown = listing(path, "alpha operator")
    finally:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    check(shown == [row for row in newest_first if row_project(int(row[-5:])) == "alpha"],
          f"{path}: a one-project caller sees only that project's rows, manager-recorded ones included", len(shown))
    check(any(type_project(int(row[-5:]) % TYPES)[0] == "default" for row in shown),
          f"{path}: rows over a type whose project is only in its manager blob are among them")

print(f"Analytics list bounds verified: {passed} checks passed.")
