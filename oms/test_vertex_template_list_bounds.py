"""Listing Vertex templates reads the types they name in a few queries, not per template.

`GET /vertex/templates` shows, to a caller limited to some projects, the templates whose named
object types and link types are all in projects the caller can see. It read each named object
type and link type with a query of its own, template by template. It now reads the projects
of every type and link type the templates name in a few batched queries. Measured as the
number of statements and the high-water mark of the session's identity map, and checked
against the templates worked out here.

Run from the repository root:  python oms/test_vertex_template_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_template_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.vertex_ops import VtxTemplate  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
TYPES = 600
LINKS = 300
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
    db.execute(models.LinkType.__table__.insert(), [{
        "id": f"link_{index:04d}", "project_id": ok_projects[index % 2], "display_name": f"Link {index}", "description": "",
        "source_object_type_id": "type_0001", "target_object_type_id": "type_0001", "cardinality": "MANY_TO_MANY",
    } for index in range(LINKS)])
    # Every template is filed in alpha; whether alpha may see it depends on what it names.
    db.execute(VtxTemplate.__table__.insert(), [{
        "id": f"row_{index:05d}", "display_name": f"Template {index}",
        "object_params": [{"name": "root", "object_type_id": f"type_{index % TYPES:04d}" if index % 50 else f"missing_{index}"}],
        "scalar_params": [], "search_arounds": [{"link_type_id": f"link_{index % LINKS:04d}" if index % 7 else f"missing_link_{index}",
                                                 "direction": "out", "depth": 1}],
        "created_at": index, "project_id": "alpha",
    } for index in range(CORPUS)])
    db.commit()


def row_visible(index):
    if index % 50:
        column, extra = type_project(index % TYPES)
        if (extra.get("__manager", {}).get("project_id") or column) != "alpha":
            return False
    return not (index % 7) or ok_projects[(index % LINKS) % 2] == "alpha"


ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="analytics-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/vertex/templates")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(response.status_code == 200, "the list answers", response.text[:300])
check(watch.peak <= CEILING, f"held at most {CEILING} rows", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements, not one per named type",
      statements.count)
shown = [row["id"] for row in response.json()]
expected = [f"row_{index:05d}" for index in range(CORPUS) if row_visible(index)]
check(shown == expected, "the templates whose named types and links are all in alpha, in creation order", (len(shown), len(expected)))
check(any(type_project(int(row[-5:]) % TYPES)[0] == "default" and int(row[-5:]) % 50 for row in shown),
      "templates over a type whose project is only in its manager blob are among them")
check(any(int(row[-5:]) % 50 == 0 for row in shown) and any(int(row[-5:]) % 7 == 0 for row in shown),
      "a template naming a type or link that no longer exists is still shown")

print(f"Vertex template list bounds verified: {passed} checks passed.")
