"""Automations belong to a project, and only its principals reach them.

`AtmAutomation` had no project, and neither had the seven tables under it, so any caller
with `execute` listed every tenant's automations, read their conditions, effects, runs and
triggered object ids, rewired them, paused them and ran them. audit_tenant_orphans named
it when the census opened. Each automation now carries `project_id`; rows made before
that have none, and only a principal who holds every project reaches them until one is
assigned (migration 0052, as Notepad documents did in 0051).

Run from the repository root:  python oms/test_automation_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'automation_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import automate_ops, models_action, production_auth  # noqa: E402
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


admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="ap-org", project_ids=["*"])
alpha = production_auth.Principal("alpha-operator", "Alpha", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="ap-org", project_ids=["alpha"])
runner = production_auth.Principal("alpha-runner", "Alpha runner", None, ["operator"], ["view", "execute"],
                                   organization_id="ap-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-operator", "Beta", None, ["operator"], ["view", "edit", "execute"],
                                 organization_id="ap-org", project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": "ap-org", "display_name": "Automate Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": "ap-org", "display_name": project}),
          f"{project} project", 201)

# --- each side builds an automation in its own project -------------------------------------
use(alpha)
made = check(client.post("/automations", json={"id": "alpha-auto", "display_name": "Alpha nightly",
                                               "project_id": "alpha"}), "alpha creates an automation")
truth(made["project_id"] == "alpha", "the automation reports its project", made)
check(client.post("/automations", json={"id": "stray", "display_name": "Stray", "project_id": "beta"}),
      "alpha cannot create an automation in beta", 403)
check(client.post("/automations", json={"id": "bad", "display_name": "Bad", "project_id": "../beta"}),
      "a project id that is not a name is refused", 422)
check(client.post("/automations/alpha-auto/conditions", json={"condition_type": "run_on_all", "config": {}}),
      "alpha adds a condition")
first_effect = check(client.post("/automations/alpha-auto/effects",
                                 json={"effect_type": "notification", "config": {"title": "hi"}}),
                     "alpha adds an effect")

use(beta)
check(client.post("/automations", json={"id": "beta-auto", "display_name": "Beta payroll watch",
                                        "project_id": "beta"}), "beta creates an automation")
check(client.post("/automations/beta-auto/conditions", json={"condition_type": "run_on_all", "config": {}}),
      "beta adds a condition")
beta_effect = check(client.post("/automations/beta-auto/effects",
                                json={"effect_type": "notification", "config": {"title": "payroll"}}),
                    "beta adds an effect")
check(client.post("/automations/beta-auto/run", json={"manual": True}), "beta runs its automation")

with SessionLocal() as db:
    created = db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type == "automate.automation.created",
        models_action.AuditLog.subject_id == "alpha-auto").one()
    truth(created.actor == "alpha-operator", "the creation is recorded under its author", created.actor)
    truth(created.payload.get("project_id") == "alpha", "the audit row names the project", created.payload)

# --- alpha reaches none of beta's ------------------------------------------------------------
use(alpha)
truth([a["id"] for a in check(client.get("/automations"), "alpha lists automations")] == ["alpha-auto"],
      "the list holds only alpha's automation")
check(client.get("/automations/beta-auto"), "alpha cannot read beta's automation", 403)
for method, path, body in (
    ("get", "conditions", None),
    ("post", "conditions", {"condition_type": "run_on_all", "config": {}}),
    ("get", "effects", None),
    ("post", "effects", {"effect_type": "notification", "config": {}}),
    ("put", "execution-settings", {"execution_mode": "sequential", "batch_size": 1}),
    ("put", "retry-config", {"max_attempts": 2}),
    ("post", "pause", None), ("post", "resume", None), ("post", "mute", None), ("post", "unmute", None),
    ("get", "dependencies", None),
    ("post", "dependencies", {"dependent_id": "alpha-auto"}),
    ("post", "run", {"manual": True}),
    ("post", "run/retry-failed-batches", None),
    ("get", "runs", None), ("get", "activities", None), ("get", "history", None),
    ("post", "project", {"project_id": "alpha"}),
):
    call = getattr(client, method)
    response = call(f"/automations/beta-auto/{path}", **({"json": body} if body is not None else {}))
    check(response, f"alpha {method} {path} on beta's automation", 403)
check(client.post("/automations/alpha-auto/dependencies", json={"dependent_id": "beta-auto"}),
      "alpha cannot make beta's automation depend on its own", 403)
check(client.post("/automations/alpha-auto/effects",
                  json={"effect_type": "fallback", "parent_effect_id": beta_effect["id"], "config": {}}),
      "a fallback cannot hang off another automation's effect", 404)
check(client.post("/automations/alpha-auto/effects",
                  json={"effect_type": "fallback", "parent_effect_id": first_effect["id"], "config": {}}),
      "a fallback hangs off this automation's own effect")
check(client.post("/automations/alpha-auto/project", json={"project_id": "beta"}),
      "alpha cannot move its automation into beta", 403)

with SessionLocal() as db:
    beta_runs = db.query(automate_ops.AtmRun).filter(automate_ops.AtmRun.automation_id == "beta-auto").count()
    beta_row = db.get(automate_ops.AtmAutomation, "beta-auto")
    truth(beta_runs == 1 and beta_row.enabled and not beta_row.muted,
          "none of alpha's refused calls ran, paused or muted beta's automation", (beta_runs, beta_row.enabled))

# --- a dependency the administrator wired does not run beta's automation as alpha -----------
use(admin)
check(client.post("/automations/alpha-auto/dependencies", json={"dependent_id": "beta-auto"}),
      "the administrator makes beta's automation depend on alpha's")
use(alpha)
run = check(client.post("/automations/alpha-auto/run", json={"manual": True}), "alpha runs its automation")
truth(run["condition_result"] is True and run["dependent_run_ids"] == [],
      "beta's dependent is not run as alpha", run)
truth(run["skipped_dependent_ids"] == ["beta-auto"], "and the run says which dependent it skipped", run)
with SessionLocal() as db:
    truth(db.query(automate_ops.AtmRun).filter(automate_ops.AtmRun.automation_id == "beta-auto").count() == 1,
          "beta's automation has no new run")
use(admin)
admin_run = check(client.post("/automations/alpha-auto/run", json={"manual": True}), "the administrator runs it")
truth(len(admin_run["dependent_run_ids"]) == 1 and admin_run["skipped_dependent_ids"] == [],
      "a caller who may run both runs the dependent too", admin_run)

# --- a caller who may run but not edit -------------------------------------------------------
use(runner)
check(client.get("/automations/alpha-auto"), "the runner reads alpha's automation")
check(client.get("/automations/alpha-auto/runs"), "the runner reads its runs")
check(client.post("/automations/alpha-auto/run", json={"manual": True}), "the runner runs it")
check(client.post("/automations/alpha-auto/conditions", json={"condition_type": "run_on_all", "config": {}}),
      "the runner cannot add a condition", 403)
check(client.post("/automations/alpha-auto/pause"), "the runner cannot pause it", 403)
check(client.put("/automations/alpha-auto/retry-config", json={"max_attempts": 3}),
      "the runner cannot change its retries", 403)
check(client.post("/automations", json={"display_name": "Runner's", "project_id": "alpha"}),
      "the runner cannot create an automation", 403)

# --- an automation made before projects ------------------------------------------------------
with SessionLocal() as db:
    db.add(automate_ops.AtmAutomation(id="legacy", display_name="Legacy", scope_mode="user_scoped", enabled=True,
                                      muted=False, owner="system", created_at=1, updated_at=1, project_id=None))
    db.commit()
use(alpha)
truth("legacy" not in [a["id"] for a in check(client.get("/automations"), "alpha lists again")],
      "an unassigned automation is in no project's list")
refused = check(client.get("/automations/legacy"), "alpha cannot read an unassigned automation", 403)
truth("not assigned to a project" in str(refused), "the refusal says why", refused)
check(client.post("/automations/legacy/run", json={"manual": True}), "nor run it", 403)
check(client.post("/automations/legacy/project", json={"project_id": "alpha"}), "nor claim it", 403)
use(admin)
truth("legacy" in [a["id"] for a in check(client.get("/automations"), "the administrator lists")],
      "a principal holding every project still sees it")
moved = check(client.post("/automations/legacy/project", json={"project_id": "alpha"}),
              "the administrator assigns it to alpha")
truth(moved["project_id"] == "alpha", "the assignment is returned", moved)
with SessionLocal() as db:
    assigned = db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type == "automate.automation.project_assigned").one()
    truth(assigned.payload == {"from": None, "to": "alpha", "project_id": "alpha"}
          and assigned.actor == "platform-admin", "the assignment is audited", (assigned.actor, assigned.payload))
use(alpha)
check(client.get("/automations/legacy"), "alpha reads it once it is in alpha")

# --- a schedule that names an automation ---------------------------------------------------
# The schedule target looked in the legacy AutomationDefinition table, found nothing, and let a
# schedule name any tenant's automation unchecked. It now resolves Automate's own automation.
SCHEDULE = {"display_name": "Nightly", "target_type": "automation", "trigger_type": "cron", "cron": "0 2 * * *"}
made = check(client.post("/schedules", json={"id": "sched_alpha", "project_id": "alpha", "target_id": "alpha-auto",
                                             **SCHEDULE}), "alpha schedules its own automation", 201)
truth(made["target_id"] == "alpha-auto", "the schedule names it", made)
check(client.post("/schedules", json={"id": "sched_cross", "project_id": "alpha", "target_id": "beta-auto", **SCHEDULE}),
      "alpha cannot schedule beta's automation", 403)
use(beta)
check(client.post("/schedules", json={"id": "sched_mismatch", "project_id": "beta", "target_id": "beta-auto",
                                      **SCHEDULE}), "beta schedules its own automation", 201)
use(admin)
with SessionLocal() as db:
    db.add(automate_ops.AtmAutomation(id="legacy2", display_name="Legacy two", scope_mode="user_scoped", enabled=True,
                                      muted=False, owner="system", created_at=1, updated_at=1, project_id=None))
    db.commit()
use(alpha)
check(client.post("/schedules", json={"id": "sched_legacy", "project_id": "alpha", "target_id": "legacy2", **SCHEDULE}),
      "alpha cannot schedule an unassigned automation", 403)
check(client.post("/schedules", json={"id": "sched_missing", "project_id": "alpha", "target_id": "no-such-auto",
                                      **SCHEDULE}), "a schedule cannot name an automation that does not exist", 404)

app.dependency_overrides.clear()
print(f"Automation project scope verified: {passed} checks.")
