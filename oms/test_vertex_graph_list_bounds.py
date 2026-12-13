"""Listing Vertex graphs checks their objects' projects in a few queries, not two per graph.

`GET /vertex/graphs` shows, to a caller limited to some projects, the graphs in those projects
whose objects and links all belong to projects the caller can see. It read the projects of
each graph's objects and of its links with two queries per graph. It now reads the projects of
every object and link the listed graphs hold in batches of 500 ids. Measured as the number of
statements and the high-water mark of the session's identity map, and checked against the
graphs worked out here.

Run from the repository root:  python oms/test_vertex_graph_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_graph_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.vertex_ops import VtxGraph  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 1_500
CEILING = 1_600
STATEMENT_CEILING = 25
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


client.post("/tenancy/organizations", json={"id": "graph-org", "display_name": "Graph Org"})
for project_id in ("alpha", "beta"):
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "graph-org", "display_name": project_id})


def object_project(index):
    return "beta" if index % 13 == 0 else "alpha"


def link_project(index):
    return "beta" if index % 17 == 0 else "alpha"


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="alpha", display_name="Pump", description="",
                             properties={"name": {"type": "string"}}, created_at=0, updated_at=0))
    db.add(models.LinkType(id="feeds", project_id="alpha", display_name="feeds", description="",
                           source_object_type_id="pump", target_object_type_id="pump", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"obj_{index:05d}", "project_id": object_project(index), "object_type_id": "pump",
        "properties": {"name": f"Pump {index}"}, "lineage": {}, "created_at": 1, "updated_at": 1, "is_active": True,
    } for index in range(CORPUS * 2)])
    db.execute(models.LinkInstance.__table__.insert(), [{
        "id": f"lnk_{index:05d}", "project_id": link_project(index), "link_type_id": "feeds",
        "source_object_id": f"obj_{2 * index:05d}", "target_object_id": f"obj_{2 * index + 1:05d}",
        "properties": {}, "created_at": 1,
    } for index in range(CORPUS)])
    db.execute(VtxGraph.__table__.insert(), [{
        "id": f"graph_{index:05d}", "display_name": f"Graph {index}", "description": None,
        # Each graph holds two objects and the link between them; every seventh also seeds an
        # object it does not show, and every eleventh names an object that no longer exists.
        "seed_object_ids": [f"obj_{(2 * index + 7) % (CORPUS * 2):05d}"] if index % 7 == 0 else [],
        "nodes": [{"id": f"obj_{2 * index:05d}", "object_type_id": "pump", "properties": {"name": "x" * 40}},
                  {"id": f"obj_{2 * index + 1:05d}" if index % 11 else f"gone_{index}", "object_type_id": "pump",
                   "properties": {}}],
        "edges": [{"id": f"lnk_{index:05d}", "source": f"obj_{2 * index:05d}", "target": f"obj_{2 * index + 1:05d}"}],
        "layout_type": "auto", "styles": {}, "owner": None, "created_at": index, "updated_at": index, "project_id": "alpha",
    } for index in range(CORPUS)])
    db.commit()


def graph_visible(index):
    objects = [2 * index] + ([2 * index + 1] if index % 11 else [])
    objects += [(2 * index + 7) % (CORPUS * 2)] if index % 7 == 0 else []
    return all(object_project(o) == "alpha" for o in objects) and link_project(index) == "alpha"


ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="graph-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/vertex/graphs")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(response.status_code == 200, "the list answers", response.text[:300])
check(watch.peak <= CEILING, f"held at most {CEILING} rows", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements, not two per graph", statements.count)
shown = [row["id"] for row in response.json()]
expected = [f"graph_{index:05d}" for index in range(CORPUS) if graph_visible(index)]
check(shown == expected, "the graphs whose objects, seeds and links are all in alpha, in creation order", (len(shown), len(expected)))
check(len(expected) < CORPUS and any(int(row[-5:]) % 11 == 0 for row in shown),
      "some graphs are hidden, and one naming a deleted object is still shown")
check(not any(int(row[-5:]) % 17 == 0 for row in shown), "a graph whose link is in another project is hidden")

print(f"Vertex graph list bounds verified: {passed} checks passed.")
