"""A pipeline canvas reads the ontology contract runs of its five newest builds only.

`GET /ui-state/pipeline/{graph_id}/canvas`, and every edit that answers with the canvas, shows
the graph's five newest builds with their ontology contract runs. It loaded every contract
run the graph ever had, with their field lineage and violations, and kept those of the five
builds. Contract runs grow with every build. It now reads the five builds first and then only
their contract runs, in the graph's own project. Measured as the high-water mark of the
session's identity map and the number of statements, and checked against the contract runs
worked out here.

Run from the repository root:  python oms/test_pipeline_canvas_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pipeline_canvas_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app.pipeline_builder_ops import PipelineBuilderBuild, PipelineBuilderGraph, PipelineOntologyContractRun  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 60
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


GRAPH = "graph_canvas"
with SessionLocal() as db:
    db.execute(PipelineBuilderGraph.__table__.insert(), [{
        "id": GRAPH, "project_id": "default", "display_name": "Canvas graph", "description": None,
        "nodes": [{"id": "source", "type": "input_dataset", "config": {}}], "edges": [], "parameters": {},
        "status": "DRAFT", "created_at": 1, "updated_at": 1,
    }])
    # Builds out of insertion order, so the newest five are not the last five inserted.
    builds = [{
        "id": f"build_{index:05d}", "graph_id": GRAPH, "status": "SUCCESS", "run_id": None, "output_asset_id": None,
        "preview": {"row_count": index}, "lineage": {}, "metrics": {}, "created_at": (index * 7919) % CORPUS + 10,
    } for index in range(CORPUS)]
    db.execute(PipelineBuilderBuild.__table__.insert(), builds)
    newest_builds = [row["id"] for row in sorted(builds, key=lambda row: -row["created_at"])[:5]]

    def contract(index, build_id, **extra):
        return {
            "id": f"contract_{index:05d}", "project_id": "default", "graph_id": GRAPH, "build_id": build_id,
            "node_id": "source", "object_type_id": "pump", "status": "PASSED", "input_rows": 1, "accepted_rows": 1,
            "rejected_rows": 0, "created_objects": 0, "updated_objects": 0, "unchanged_objects": 1,
            "quarantine_asset_id": None, "field_lineage": [{"padding": "x" * 60}], "violations": [],
            "created_at": index, **extra,
        }

    contracts = [contract(index, f"build_{index:05d}") for index in range(CORPUS)]
    # Two more runs for each newest build, so a build shows more than one, newest first.
    contracts += [contract(CORPUS + offset * 10 + slot, build_id)
                  for offset, build_id in enumerate(newest_builds) for slot in range(2)]
    # A run naming a newest build under another graph, and one filed under another project,
    # belong to neither this graph's canvas.
    contracts.append(contract(CORPUS * 2, newest_builds[0], graph_id="graph_other"))
    contracts.append(contract(CORPUS * 2 + 1, newest_builds[0], project_id="elsewhere"))
    db.execute(PipelineOntologyContractRun.__table__.insert(), contracts)
    db.commit()

expected = {
    build_id: [row["id"] for row in sorted(contracts, key=lambda row: -row["created_at"])
               if row["build_id"] == build_id and row["graph_id"] == GRAPH and row["project_id"] == "default"]
    for build_id in newest_builds
}

with IdentityMapWatch() as watch, StatementCount() as statements:
    response = client.get(f"/ui-state/pipeline/{GRAPH}/canvas")
check(response.status_code == 200, "the canvas answers", response.text[:300])
shown = response.json()["outputs"]["builds"]
check(watch.peak <= CEILING, f"held at most {CEILING} rows, not every contract run", watch.peak)
check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements.count)
check([row["id"] for row in shown] == newest_builds, "the five newest builds, newest first", [row["id"] for row in shown])
check({row["id"]: [run["id"] for run in row["ontology_contracts"]] for row in shown} == expected,
      "each build's own contract runs, newest first",
      {row["id"]: [run["id"] for run in row["ontology_contracts"]] for row in shown})
check(all(len(row["ontology_contracts"]) == 3 for row in shown), "three contract runs for each shown build")
check(all(row["row_count"] == int(row["id"][-5:]) for row in shown), "builds carry their row counts")

with SessionLocal() as db:
    db.query(PipelineBuilderBuild).delete()
    db.commit()
empty = client.get(f"/ui-state/pipeline/{GRAPH}/canvas")
check(empty.status_code == 200 and empty.json()["outputs"]["builds"] == [], "a graph with no builds shows none")

print(f"Pipeline canvas bounds verified: {passed} checks passed.")
