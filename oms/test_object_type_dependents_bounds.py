"""The Ontology Manager finds a type's dependent pipelines without loading every graph.

The object type page behind `GET /ui-state/ontology/object-types/{id}`, which every Manager edit
also returns, lists the pipeline graph nodes that read or write the type. It loaded every
pipeline graph in the project as a full row, edges and parameters included, to look at their
nodes. It now reads only each graph's id, name and nodes, in batches. Measured as the
high-water mark of the session's identity map, and checked against the dependents worked out
here.

Run from the repository root:  python oms/test_object_type_dependents_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_type_dependents_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.pipeline_builder_ops import PipelineBuilderGraph  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 100
STATEMENT_CEILING = 80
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


def refers(index):
    return index % 9 == 0


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"name": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    graphs = [{
        "id": f"graph_{index:05d}", "project_id": "default", "display_name": f"Graph {index}", "description": None,
        "nodes": [{"id": "read", "type": "input_dataset", "config": {}},
                  {"id": f"write_{index}", "type": "ontology_output",
                   "config": {"object_type_id": "pump" if refers(index) else "valve"}}],
        "edges": [{"source": "read", "target": f"write_{index}", "padding": "x" * 60}], "parameters": {"padding": "x" * 60},
        "status": "DRAFT", "created_at": 1, "updated_at": 1,
    } for index in range(CORPUS)]
    # A graph in another project that names the type is not this type's dependent.
    graphs.append({**graphs[0], "id": "graph_elsewhere", "project_id": "elsewhere"})
    db.execute(PipelineBuilderGraph.__table__.insert(), graphs)
    db.commit()

expected = [{"type": "pipeline_graph", "id": f"graph_{index:05d}", "display_name": f"Graph {index}", "node_id": f"write_{index}"}
            for index in range(CORPUS) if refers(index)]

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get("/ui-state/ontology/object-types/pump")
check(response.status_code == 200, "the page answers", response.text[:300])
dependents = response.json()["cards"]["dependents"]
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every graph", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check(dependents["count"] == len(expected), "every graph in the project that names the type", dependents["count"])
check(sorted(dependents["rows"], key=lambda row: row["id"]) == expected, "each with its name and node", dependents["rows"][:3])

print(f"Object type dependents bounds verified: {passed} checks passed.")
