"""Listing Object Views reads their object types in a few queries, not one per view.

`GET /object-views` shows the views whose object type is in a project the caller can see. For
a caller limited to some projects it found each view's project by reading the view's object
type, whole, one query per view. It now reads the id, project and properties of all the views'
types in batches and works out each project from those. Measured as the number of statements
and the high-water mark of the session's identity map, and checked against the views worked
out here, for an administrator and for a caller who sees one project.

Run from the repository root:  python oms/test_object_view_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_view_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.object_views_ops import OvView  # noqa: E402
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
client.post("/tenancy/organizations", json={"id": "view-org", "display_name": "View Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "view-org", "display_name": project_id})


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
    # A view over every type, and some over a type that no longer exists.
    db.execute(OvView.__table__.insert(), [{
        "id": f"view_{index:05d}", "object_type_id": f"type_{index % TYPES:04d}" if index % 50 else f"missing_{index}",
        "form_factor": "full", "panel_mode": None, "panel_config": {}, "default_tab_id": None, "auto_publish": True,
        "published_version_id": None, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()


def view_project(index):
    if index % 50 == 0:
        return None
    column, extra = type_project(index % TYPES)
    return extra.get("__manager", {}).get("project_id") or column


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/object-views")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not one per type",
          statements.count)
    return [row["id"] for row in response.json()]


shown = listing("administrator")
check(shown == [f"view_{index:05d}" for index in range(CORPUS)],
      "an administrator sees every view, in creation order", len(shown))

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="view-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
expected = [f"view_{index:05d}" for index in range(CORPUS) if view_project(index) == "alpha"]
check(shown == expected, "a one-project caller sees only that project's views, manager-recorded ones included", len(shown))
check(any(type_project(int(view[-5:]) % TYPES)[0] == "default" for view in shown),
      "views over a type whose project is only in its manager blob are among them")

print(f"Object view list bounds verified: {passed} checks passed.")
