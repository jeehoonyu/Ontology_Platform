"""Listing Contour analyses reads their datasets' projects in a few queries.

`GET /analytics/contour` shows the analyses whose dataset still exists, is visible to the
caller and is still in the analysis's own project. It found each dataset by reading it whole,
one query per analysis. It now reads the id and project of every analysis's dataset in
batches of 500 and decides each row as before. Measured as the number of statements and the
high-water mark of the session's identity map, and checked against the rows worked out here,
for an administrator and for a caller who sees one project.

Run from the repository root:  python oms/test_contour_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'contour_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.analytics import ContourAnalysis  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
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
client.post("/tenancy/organizations", json={"id": "contour-org", "display_name": "Contour Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "contour-org", "display_name": project_id})


def asset_project(index):
    return ok_projects[index % 2]


def analysis_project(index):
    # Some analyses predate the project column; some name a project their dataset has left.
    if index % 97 == 0:
        return None
    if index % 7 == 0:
        return ok_projects[(index + 1) % 2]
    return asset_project(index)


def asset_id(index):
    # Some analyses name a dataset that no longer exists.
    return f"missing_{index}" if index % 50 == 0 else f"asset_{index:05d}"


with SessionLocal() as db:
    db.execute(models.DataAsset.__table__.insert(), [{
        "id": f"asset_{index:05d}", "project_id": asset_project(index), "display_name": f"Asset {index}",
        "description": "", "kind": "dataset", "asset_schema": {}, "records": [{"padding": "x" * 60}],
        "created_at": 1, "updated_at": 1,
    } for index in range(CORPUS) if index % 50])
    db.execute(ContourAnalysis.__table__.insert(), [{
        "id": f"contour_{index:05d}", "display_name": f"Contour {index}", "input_asset_id": asset_id(index),
        "boards": [], "project_id": analysis_project(index), "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()


def expected(index, projects):
    if index % 50 == 0:
        return False
    project = analysis_project(index)
    if project is None:
        return projects is None
    if projects is not None and project not in projects:
        return False
    return project == asset_project(index) and (projects is None or asset_project(index) in projects)


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/analytics/contour")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not one per analysis",
          statements.count)
    return [row["id"] for row in response.json()]


newest_first = list(reversed(range(CORPUS)))
shown = listing("administrator")
check(shown == [f"contour_{index:05d}" for index in newest_first if expected(index, None)],
      "an administrator sees every analysis whose dataset exists and is in its project, newest first", len(shown))
check("contour_00097" in shown, "an administrator sees an analysis that predates the project column")
check("contour_00007" not in shown and "contour_00050" not in shown,
      "an analysis whose dataset moved away or no longer exists is not shown")
ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="contour-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(shown == [f"contour_{index:05d}" for index in newest_first if expected(index, {"alpha"})],
      "a one-project caller sees only that project's analyses over that project's datasets", len(shown))
check(shown and "contour_00097" not in shown, "a one-project caller does not see an analysis with no project")

print(f"Contour list bounds verified: {passed} checks passed.")
