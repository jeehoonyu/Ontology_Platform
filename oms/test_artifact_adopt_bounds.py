"""Adopting a resource looks for the artifact already made from it without loading them all.

`POST /artifacts/adopt` returns the artifact already made from the same resource when one
exists. To find it, it loaded every artifact in the project as full rows and compared their
metadata, and a project's artifacts only grow. It now reads each artifact's id and metadata
in batches and loads only the one that matches. Measured as the high-water mark of the
session's identity map, and checked against the answers the old scan gave.

Run from the repository root:  python oms/test_artifact_adopt_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'artifact_adopt_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 50
STATEMENT_CEILING = 50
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


from app.platform_runtime import PlatformArtifact  # noqa: E402


def graph(graph_id):
    response = client.post("/data-assets", json={
        "id": f"{graph_id}_input", "display_name": "Adopt input", "kind": "dataset", "asset_schema": {}, "records": [{"id": "1"}],
    })
    check(response.status_code in (200, 201), "input dataset made", response.text[:300])
    response = client.post("/pipeline-builder/graphs", json={
        "id": graph_id, "display_name": f"Graph {graph_id}",
        "nodes": [{"id": "input", "type": "input_dataset", "config": {"asset_id": f"{graph_id}_input"}}], "edges": [],
    })
    check(response.status_code == 201, "graph made", response.text[:300])


def adopt(graph_id):
    response = client.post("/artifacts/adopt", json={"resource_type": "pipeline_builder_graph", "resource_id": graph_id})
    check(response.status_code == 201, "adopt answers", response.text[:300])
    return response.json()


graph("adopt_graph")
first = adopt("adopt_graph")
check(first["artifact_type"] == "pipeline", "the first adoption makes a pipeline artifact", first)

with SessionLocal() as db:
    db.execute(PlatformArtifact.__table__.insert(), [
        {"id": f"artifact_{index:05d}", "project_id": "default", "artifact_type": "pipeline",
         "display_name": f"Artifact {index}", "status": "DRAFT", "current_revision": 1, "lock_version": 1,
         "owner": "workspace", "created_at": 1, "updated_at": 1,
         "metadata": {"source_key": f"pipeline_builder_graph:other_{index}", "notes": "x" * 50}}
        for index in range(CORPUS)
    ] + [
        {"id": "artifact_elsewhere", "project_id": "elsewhere", "artifact_type": "pipeline",
         "display_name": "Another project's", "status": "DRAFT", "current_revision": 1, "lock_version": 1,
         "owner": "workspace", "created_at": 1, "updated_at": 1,
         "metadata": {"source_key": "pipeline_builder_graph:second_graph"}},
    ])
    db.commit()
    total = db.query(PlatformArtifact).count()
check(total == CORPUS + 2, "the corpus is in place", total)

with IdentityMapWatch() as watch, StatementCount() as statements:
    again = adopt("adopt_graph")
check(again["id"] == first["id"], "adopting again returns the artifact already made", again.get("id"))
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every artifact", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)

graph("second_graph")
with IdentityMapWatch() as watch:
    second = adopt("second_graph")
check(second["id"] not in (first["id"], "artifact_elsewhere"),
      "another project's artifact from the same resource is not returned", second.get("id"))
check(watch.peak <= CEILING, f"a new adoption held at most {CEILING} rows", watch.peak)
with SessionLocal() as db:
    total = db.query(PlatformArtifact).count()
check(total == CORPUS + 3, "the new adoption made one artifact", total)

print(f"Artifact adopt bounds verified: {passed} checks passed.")
