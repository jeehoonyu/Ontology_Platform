"""Autopilot workflows belong to a project, and changing a board needs `edit`.

A workflow dependency graph had no project and its routes held no principal: anyone past
the router's `edit` gate listed every tenant's workflows, added steps to any of them and read
any graph. Boards were found with `view` alone, so a viewer could create a board and rewrite
a board's state rules. Now a workflow names its project, making or changing one needs `edit`
there, reading its graph needs `view`, and the list holds only the caller's projects. A
workflow made before migration 0061 has none and is reachable only by a principal who holds
every project, who can assign it. Creating a board or adding a state rule needs `edit` on
the tracked type's project.

Run from the repository root:  python oms/test_ap_workflow_project_scope.py
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ap_workflow_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import autopilot_ops, models, models_action, production_auth  # noqa: E402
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


ORG = "ap-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-user", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
# Edits beta, and views alpha through a viewer membership: past the router's `edit` gate, but
# only a viewer where the alpha checks below apply.
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["editor"], ["view", "edit"],
                                         organization_id=ORG, project_ids=["beta"])
beta = production_auth.Principal("beta-user", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "AP Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)
check(client.put("/tenancy/projects/alpha/members/alpha-viewer",
                 json={"principal_id": "alpha-viewer", "role": "viewer"}), "alpha-viewer is a viewer of alpha")

with SessionLocal() as db:
    now = int(time.time())
    db.add(models.ObjectType(id="AlphaTicket", project_id="alpha", display_name="Ticket", description="",
                             properties={"status": {"type": "string"}}, created_at=now, updated_at=now))
    db.add(autopilot_ops.ApWorkflow(id="legacy_wf", display_name="Legacy", created_at=1))
    db.commit()

# --- Workflows ----------------------------------------------------------------------------------
use(alpha)
mine = check(client.post("/autopilot/workflows", json={"id": "alpha_wf", "project_id": "alpha", "display_name": "Alpha"}),
             "alpha makes a workflow in alpha", 201)
truth(mine["project_id"] == "alpha", "the workflow records alpha", mine)
check(client.post("/autopilot/workflows", json={"id": "sneak", "project_id": "beta", "display_name": "Sneak"}),
      "alpha cannot make a workflow in beta", 403)
check(client.post("/autopilot/workflows/alpha_wf/steps", json={"id": "s1", "name": "ingest"}), "alpha adds a step", 201)
use(beta)
check(client.post("/autopilot/workflows", json={"id": "beta_wf", "project_id": "beta", "display_name": "Beta"}),
      "beta makes its own workflow", 201)
check(client.post("/autopilot/workflows/beta_wf/steps", json={"id": "b1", "name": "secret step"}), "beta adds a step", 201)

use(alpha)
listed = check(client.get("/autopilot/workflows"), "alpha lists workflows")
truth([row["id"] for row in listed] == ["alpha_wf"], "alpha lists only its own workflow", listed)
check(client.post("/autopilot/workflows/beta_wf/steps", json={"id": "x1", "name": "injected"}),
      "alpha cannot add a step to beta's workflow", 403)
check(client.get("/autopilot/workflows/beta_wf/dependency-graph"), "alpha cannot read beta's graph", 403)
refused = check(client.get("/autopilot/workflows/legacy_wf/dependency-graph"),
                "alpha cannot read an unassigned workflow", 403)
truth("not assigned" in refused.get("detail", ""), "the refusal says why", refused)
check(client.post("/autopilot/workflows/legacy_wf/project", json={"project_id": "alpha"}),
      "alpha cannot claim an unassigned workflow", 403)
graph = check(client.get("/autopilot/workflows/alpha_wf/dependency-graph"), "alpha reads its own graph")
truth(graph["topological_order"] == ["s1"], "the graph holds alpha's step", graph)
check(client.get("/autopilot/workflows/missing/dependency-graph"), "a missing workflow is 404", 404)

use(alpha_viewer)
check(client.get("/autopilot/workflows/alpha_wf/dependency-graph"), "a viewer reads the graph")
check(client.post("/autopilot/workflows/alpha_wf/steps", json={"id": "v1", "name": "viewer step"}),
      "a viewer cannot add a step", 403)
check(client.post("/autopilot/workflows", json={"id": "viewer_wf", "project_id": "alpha", "display_name": "V"}),
      "a viewer cannot make a workflow", 403)

use(admin)
everything = check(client.get("/autopilot/workflows"), "the admin lists every workflow")
truth({row["id"] for row in everything} == {"alpha_wf", "beta_wf", "legacy_wf"}, "all three", everything)
check(client.get("/autopilot/workflows/legacy_wf/dependency-graph"), "the admin reads the legacy graph")
moved = check(client.post("/autopilot/workflows/legacy_wf/project", json={"project_id": "alpha"}),
              "the admin assigns the legacy workflow to alpha")
truth(moved["project_id"] == "alpha", "it is alpha's now", moved)
use(alpha)
check(client.get("/autopilot/workflows/legacy_wf/dependency-graph"), "alpha reads it once assigned")
check(client.post("/autopilot/workflows/legacy_wf/project", json={"project_id": "beta"}),
      "alpha cannot move it into beta", 403)
with SessionLocal() as db:
    audit = (db.query(models_action.AuditLog)
             .filter(models_action.AuditLog.event_type == "autopilot.workflow.project_assigned").all())
    truth(len(audit) == 1 and audit[0].actor == "platform-admin" and audit[0].payload["from"] is None,
          "the assignment is audited with the caller", [(row.actor, row.payload) for row in audit])

# --- Boards: writes need edit -------------------------------------------------------------------
use(alpha_viewer)
check(client.post("/autopilot/boards", json={"id": "viewer_board", "display_name": "V", "object_type_id": "AlphaTicket",
                                             "state_property": "status"}),
      "a viewer cannot create a board", 403)
use(alpha)
check(client.post("/autopilot/boards", json={"id": "alpha_board", "display_name": "Tickets", "object_type_id": "AlphaTicket",
                                             "state_property": "status"}),
      "alpha creates a board over its type", 201)
use(alpha_viewer)
check(client.get("/autopilot/boards/alpha_board"), "a viewer reads the board")
check(client.post("/autopilot/boards/alpha_board/state-rules", json={"state": "Done", "prop": "status", "value": "x"}),
      "a viewer cannot rewrite the board's rules", 403)
use(alpha)
check(client.post("/autopilot/boards/alpha_board/state-rules", json={"state": "Done", "prop": "status", "value": "x"}),
      "alpha adds a rule", 201)
use(beta)
check(client.post("/autopilot/boards/alpha_board/state-rules", json={"state": "X", "prop": "status"}),
      "beta cannot find alpha's board", 404)

app.dependency_overrides.clear()
print(f"Autopilot workflow project scope verified: {passed} checks.")
