"""Monitoring views belong to projects and read only their own project's data.

A monitoring view had no project and its routes named no caller. Anyone with `edit` could
list every tenant's views and evaluate them, and a check could name any tenant's dataset or
pipeline: evaluating the view then reported that dataset's row count, its missing columns,
how stale it was and how the pipeline's last build went. A view now carries `project_id`,
its checks may name only that project's datasets and pipelines, and evaluation reads nothing
outside it. A view made before that has none and is reachable only by a principal who holds
every project until it is assigned (migration 0055).

Run from the repository root:  python oms/test_monitoring_view_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'monitoring_view_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, models_action, observability, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ORG = "mv-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Monitoring Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

with SessionLocal() as db:
    db.add(models.DataAsset(id="alpha-ds", project_id="alpha", display_name="Alpha data", description="",
                            asset_schema={"a": "string"}, records=[{"a": 1}], created_at=1, updated_at=1))
    db.add(models.DataAsset(id="beta-ds", project_id="beta", display_name="Beta secret data", description="",
                            asset_schema={"salary": "number", "ssn": "string"},
                            records=[{"salary": 1}, {"salary": 2}, {"salary": 3}], created_at=1, updated_at=1))
    db.add(models.PipelineDefinition(id="beta-pipe", project_id="beta", display_name="Beta pipe", description="",
                                     input_asset_id="beta-ds", steps=[], created_at=1, updated_at=1))
    db.add(models.PipelineRun(id="beta-run", project_id="beta", pipeline_id="beta-pipe", status="FAILED",
                              input_asset_id="beta-ds", created_at=1))
    db.add(observability.MonitoringView(id="legacy-view", display_name="Legacy", scope={},
                                        checks=[{"type": "row_count", "dataset_id": "beta-ds"}], created_at=1))
    db.commit()

# --- Creating ---------------------------------------------------------------------------------
use(alpha)
view = check(client.post("/observability/monitoring-views", json={
    "id": "alpha-view", "project_id": "alpha", "display_name": "Alpha view",
    "checks": [{"type": "row_count", "dataset_id": "alpha-ds", "min": 1},
               {"type": "schema", "dataset_id": "alpha-ds", "expected_columns": ["a"]}]}), "alpha makes a view")
truth(view["project_id"] == "alpha", "the view records its project", view)
check(client.post("/observability/monitoring-views", json={"id": "sneak", "project_id": "beta", "display_name": "S"}),
      "alpha cannot make a view in beta", 403)
for target in ({"type": "row_count", "dataset_id": "beta-ds"},
               {"type": "schema", "dataset_id": "beta-ds", "expected_columns": ["salary"]},
               {"type": "build_status", "pipeline_id": "beta-pipe"}):
    response = client.post("/observability/monitoring-views", json={
        "project_id": "alpha", "display_name": "Probe", "checks": [target]})
    truth(response.status_code == 422, f"a check on beta's data is refused: {target}", response.text[:300])
    truth("Beta secret data" not in response.text and "salary" not in response.text,
          "the refusal says nothing about beta's data", response.text[:300])
missing = client.post("/observability/monitoring-views", json={
    "project_id": "alpha", "display_name": "Probe", "checks": [{"type": "row_count", "dataset_id": "no-such"}]})
existing = client.post("/observability/monitoring-views", json={
    "project_id": "alpha", "display_name": "Probe", "checks": [{"type": "row_count", "dataset_id": "beta-ds"}]})
truth(missing.status_code == existing.status_code == 422
      and missing.json()["detail"].replace("no-such", "X") == existing.json()["detail"].replace("beta-ds", "X"),
      "another project's dataset reads exactly as a missing one", (missing.text, existing.text))

# --- Listing and evaluating ---------------------------------------------------------------------
use(beta)
check(client.post("/observability/monitoring-views", json={
    "id": "beta-view", "project_id": "beta", "display_name": "Beta view",
    "checks": [{"type": "build_status", "pipeline_id": "beta-pipe"}]}), "beta makes a view over its own pipeline")
listed = {row["id"] for row in check(client.get("/observability/monitoring-views"), "beta lists views")}
truth(listed == {"beta-view"}, "beta lists only beta's view", listed)
check(client.post("/observability/monitoring-views/alpha-view/evaluate"), "beta cannot evaluate alpha's view", 403)
check(client.post("/observability/monitoring-views/alpha-view/project", json={"project_id": "beta"}),
      "beta cannot move alpha's view", 403)
evaluated = check(client.post("/observability/monitoring-views/beta-view/evaluate"), "beta evaluates its view")
truth(evaluated["overall"] == "failed", "beta's own failed build still shows to beta", evaluated)

use(alpha)
listed = {row["id"] for row in check(client.get("/observability/monitoring-views"), "alpha lists views")}
truth(listed == {"alpha-view"}, "alpha lists only alpha's view, not beta's or the unassigned one", listed)
evaluated = check(client.post("/observability/monitoring-views/alpha-view/evaluate"), "alpha evaluates its view")
truth(evaluated["overall"] == "ok", "alpha's checks read alpha's dataset", evaluated)
response = client.post("/observability/monitoring-views/legacy-view/evaluate")
truth(response.status_code == 403 and "not assigned to a project" in response.text,
      "an unassigned view is refused to a one-project caller", response.text[:300])

# A view whose stored checks already name another project's data (written before this change,
# or moved by an administrator) reads that data as missing rather than reporting on it.
with SessionLocal() as db:
    row = db.get(observability.MonitoringView, "alpha-view")
    row.checks = [{"type": "row_count", "dataset_id": "beta-ds", "min": 0},
                  {"type": "schema", "dataset_id": "beta-ds", "expected_columns": ["salary"]},
                  {"type": "build_status", "pipeline_id": "beta-pipe"}]
    db.commit()
evaluated = check(client.post("/observability/monitoring-views/alpha-view/evaluate"), "alpha evaluates stale checks")
truth(all(result["status"] == "unknown" for result in evaluated["results"]),
      "every check on beta's data reads as not found", evaluated)
details = [result.get("detail") or {} for result in evaluated["results"]]
truth(all(set(detail) <= {"reason"} for detail in details),
      "no row count, column or build status of beta's leaks", details)

# --- Assigning ----------------------------------------------------------------------------------
check(client.post("/observability/monitoring-views/legacy-view/project", json={"project_id": "alpha"}),
      "a one-project caller cannot claim an unassigned view", 403)
use(admin)
check(client.post("/observability/monitoring-views/legacy-view/project", json={"project_id": "alpha"}),
      "a view whose checks name beta's data cannot move into alpha", 422)
moved = check(client.post("/observability/monitoring-views/legacy-view/project", json={"project_id": "beta"}),
              "the administrator assigns the unassigned view to beta, where its data is")
truth(moved["project_id"] == "beta", "the view now belongs to beta", moved)
use(beta)
evaluated = check(client.post("/observability/monitoring-views/legacy-view/evaluate"), "beta evaluates the moved view")
truth(evaluated["results"][0]["detail"]["row_count"] == 3, "the moved view reads beta's dataset", evaluated)

with SessionLocal() as db:
    rows = db.query(models_action.AuditLog).filter(models_action.AuditLog.subject_type == "monitoring_view").all()
    actors = {(row.event_type, row.subject_id): row.actor for row in rows}
    assigned = [row.payload for row in rows if row.event_type == "observability.monitoring_view.project_assigned"]
truth(actors.get(("observability.monitoring_view.created", "alpha-view")) == "alpha-editor",
      "the creation is audited to the caller", actors)
truth(assigned == [{"from": None, "to": "beta", "project_id": "beta"}],
      "the assignment is audited from nothing to beta", assigned)
truth(actors.get(("observability.monitoring_view.project_assigned", "legacy-view")) == "platform-admin",
      "the assignment is audited to the caller", actors)

app.dependency_overrides.pop(production_auth.current_principal, None)
print(f"Monitoring view project scope verified: {passed} checks passed.")
