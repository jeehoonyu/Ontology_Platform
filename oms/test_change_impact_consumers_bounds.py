"""An ontology change-impact report finds dependent consumers without loading them all.

`POST /ontology/changes/impact` lists the pipeline graphs, Workshop modules and artifacts that
reference the object type. It loaded every graph, module and artifact in the project as full
rows, and then read each artifact's current revision with a query of its own. It now reads
only the columns each match needs, in batches, joins each artifact's current revision state
into the same read, and keeps only the matches. Measured as the high-water mark of the
session's identity map and the number of statements, and checked against the answers the
old scan gave.

Run from the repository root:  python oms/test_change_impact_consumers_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'change_impact_consumers_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import apps, models, pipeline_builder_ops  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.platform_runtime import ArtifactRevision, PlatformArtifact  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 50
STATEMENT_CEILING = 40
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


def graph_refers(index):
    return index % 7 == 0


def module_refers(index):
    return index % 11 == 0


def artifact_refers(index):
    # Every artifact's first revision names the type; only the current one counts.
    return index % 13 == 0


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    for project in ("default", "elsewhere"):
        db.execute(pipeline_builder_ops.PipelineBuilderGraph.__table__.insert(), [{
            "id": f"{project}_graph_{index:05d}", "project_id": project, "display_name": f"Graph {index}",
            "nodes": [{"id": "n", "type": "input_dataset", "config": {"object_type_id": "pump" if graph_refers(index) else "valve"}}],
            "edges": [], "parameters": {}, "status": "DRAFT", "created_at": 1, "updated_at": 1,
        } for index in range(CORPUS)])
        db.execute(apps.WorkshopModule.__table__.insert(), [{
            "id": f"{project}_module_{index:05d}", "project_id": project, "display_name": f"Module {index}",
            "variables": {}, "widgets": [{"type": "table", "object_type_id": "pump" if module_refers(index) else "valve"}],
            "layout": {}, "created_at": 1, "updated_at": 1,
        } for index in range(CORPUS)])
        db.execute(PlatformArtifact.__table__.insert(), [{
            "id": f"{project}_artifact_{index:05d}", "project_id": project, "artifact_type": "pipeline",
            "display_name": f"Artifact {index}", "status": "DRAFT", "current_revision": 2, "lock_version": 1,
            "owner": "workspace", "metadata": {}, "created_at": 1, "updated_at": 1,
        } for index in range(CORPUS)])
        db.execute(ArtifactRevision.__table__.insert(), [{
            "id": f"{project}_revision_{index:05d}_{revision}", "artifact_id": f"{project}_artifact_{index:05d}",
            "revision": revision, "state": {"source": "pump" if revision == 1 or artifact_refers(index) else "valve", "padding": "x" * 40},
            "layout": {}, "validation": {}, "author": "test", "published": False, "created_at": 1,
        } for index in range(CORPUS) for revision in (1, 2)])
    db.commit()


def impact(changes):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post("/ontology/changes/impact", json={"object_type_id": "pump", "changes": changes})
    check(response.status_code == 200, "the report answers", response.text[:300])
    check(watch.peak <= CEILING, f"the report held at most {CEILING} rows, not every consumer", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"at most {STATEMENT_CEILING} statements, not one per artifact", statements.count)
    return response.json()


expected_pipelines = {f"default_graph_{index:05d}" for index in range(CORPUS) if graph_refers(index)}
expected_workshops = {f"default_module_{index:05d}" for index in range(CORPUS) if module_refers(index)}
expected_artifacts = {f"default_artifact_{index:05d}" for index in range(CORPUS) if artifact_refers(index)}

for changes in ([], [{"operation": "delete", "property_name": "site"}]):
    report = impact(changes)
    affected = report["affected"]
    pipelines = [row["id"] for row in affected["pipelines"]]
    workshops = [row["id"] for row in affected["workshops"]]
    artifacts = [row["id"] for row in affected["artifacts"]]
    check(set(pipelines) == expected_pipelines and len(pipelines) == len(expected_pipelines),
          "every graph in the project that names the type, and no other", len(pipelines))
    check(set(workshops) == expected_workshops and len(workshops) == len(expected_workshops),
          "every module in the project that names the type, and no other", len(workshops))
    check(set(artifacts) == expected_artifacts and len(artifacts) == len(expected_artifacts),
          "every artifact whose current revision names the type, and no other", len(artifacts))
    check(all(row["artifact_type"] == "pipeline" and row["display_name"].startswith("Artifact ") for row in affected["artifacts"]),
          "artifacts carry their type and name", affected["artifacts"][:2])
    check(all(row["display_name"].startswith("Graph ") for row in affected["pipelines"]), "graphs carry their names")
    check(all(row["display_name"].startswith("Module ") for row in affected["workshops"]), "modules carry their names")
    summary = report["summary"]
    check((summary["pipelines"], summary["workshops"], summary["artifacts"])
          == (len(expected_pipelines), len(expected_workshops), len(expected_artifacts)), "the summary counts match", summary)
    check(any(w["code"] == "PIPELINE_DEPENDENCY" for w in report["warnings"]), "the pipeline warning stands", report["warnings"])

# An artifact whose current revision is missing still fails the report as it did.
with SessionLocal() as db:
    db.query(ArtifactRevision).filter(ArtifactRevision.id == "default_revision_00004_2").delete()
    db.commit()
response = client.post("/ontology/changes/impact", json={"object_type_id": "pump", "changes": []})
check(response.status_code == 404 and "Revision 2 not found" in response.text, "a missing current revision still answers 404", response.text[:300])

print(f"Change impact consumer bounds verified: {passed} checks passed.")
