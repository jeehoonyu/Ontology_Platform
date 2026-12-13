"""Replaying a pipeline delivery finds the earlier build without loading every build.

`POST /pipeline-builder/graphs/{graph_id}/deliver` with an execution job id answers with the
build that job already delivered, so a retried job does not deliver twice. It found that build
by loading every build the graph ever had, with its preview, lineage and metrics, and keeping
the newest whose metrics name the job. It now reads only each build's id and metrics, newest
first and in batches, stops at the first match, and loads that one build. Measured as the
high-water mark of the session's identity map and the number of statements, and checked
against the build worked out here.

Run from the repository root:  python oms/test_pipeline_delivery_replay_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pipeline_delivery_replay_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app.pipeline_builder_ops import PipelineBuilderBuild, PipelineBuilderGraph  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 20
STATEMENT_CEILING = 20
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


GRAPH = "graph_delivery"
with SessionLocal() as db:
    db.execute(PipelineBuilderGraph.__table__.insert(), [{
        "id": GRAPH, "project_id": "default", "display_name": "Delivery graph", "description": None,
        "nodes": [{"id": "source", "type": "input_dataset", "config": {}}], "edges": [], "parameters": {},
        "status": "DRAFT", "created_at": 1, "updated_at": 1,
    }])

    def build(index, job, created_at, graph_id=GRAPH):
        return {
            "id": f"build_{index:05d}", "graph_id": graph_id, "status": "SUCCESS", "run_id": f"run_{index:05d}",
            "output_asset_id": f"asset_{index:05d}", "preview": {"row_count": index, "rows": [{"padding": "x" * 60}]},
            "lineage": {"source": index}, "metrics": {"execution_job_id": job, "transaction_id": f"txn_{index:05d}"},
            "created_at": created_at,
        }

    builds = [build(index, f"job_{index:05d}", (index * 7919) % CORPUS + 100) for index in range(CORPUS)]
    # The job delivered twice: the newer build is the answer.
    builds.append(build(CORPUS, "job_repeat", 50))
    builds.append(build(CORPUS + 1, "job_repeat", 60))
    # The same job under another graph is not this graph's delivery, however new.
    builds.append(build(CORPUS + 2, "job_repeat", CORPUS * 10, graph_id="graph_other"))
    db.execute(PipelineBuilderBuild.__table__.insert(), builds)
    db.commit()


def deliver(job):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post(f"/pipeline-builder/graphs/{GRAPH}/deliver", json={"execution_job_id": job})
    check(response.status_code == 200, f"the replay of {job} answers", response.text[:300])
    return response.json(), watch.peak, statements.count


oldest = min(builds[:CORPUS], key=lambda row: row["created_at"])
for job, expected in (("job_repeat", builds[CORPUS + 1]), (oldest["metrics"]["execution_job_id"], oldest)):
    body, peak, statements = deliver(job)
    check(peak <= CEILING, f"held at most {CEILING} rows, not every build", peak)
    check(statements <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements", statements)
    check(body["idempotent_replay"] is True and body["status"] == "DELIVERED", "answered as a replay", body)
    check((body["build_id"], body["run_id"], body["output_asset_id"], body["transaction_id"], body["records_out"])
          == (expected["id"], expected["run_id"], expected["output_asset_id"], expected["metrics"]["transaction_id"],
              expected["preview"]["row_count"]), "the newest build this job delivered on this graph", body)
    check(body["lineage"] == expected["lineage"] and body["metrics"] == expected["metrics"], "with its lineage and metrics")

print(f"Pipeline delivery replay bounds verified: {passed} checks passed.")
