"""An event subscription watches one project's events.

A subscription had no project. Anyone with `view` listed every tenant's subscriptions, and
evaluating one matched the latest ops events of every project, so a subscription with no
filters returned another tenant's event titles and payloads. Now a subscription names its
project, making one needs `edit` there, the list holds only the caller's projects, and
evaluating one needs `view` there and reads only that project's events. A subscription made
before migration 0062 has none and is reachable only by a principal who holds every project,
who can assign it.

Run from the repository root:  python oms/test_event_subscription_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'event_subscription_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models_action, ops_control, platform_core, production_auth  # noqa: E402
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


ORG = "evt-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-user", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-user", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Event Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

with SessionLocal() as db:
    platform_core._ensure_tables(db)
    ops_control.record_ops_event(db, source="pipeline", event_type="pipeline.failed", severity="high",
                                 title="Alpha load failed", project_id="alpha", evaluate_alerts=False)
    ops_control.record_ops_event(db, source="pipeline", event_type="pipeline.failed", severity="high",
                                 title="Beta payroll export failed", payload={"secret": "beta-only"},
                                 project_id="beta", evaluate_alerts=False)
    db.add(platform_core.EventSubscription(id="legacy_sub", display_name="Legacy", description=None, filters={},
                                           target={}, active=True, created_at=1, updated_at=1))
    db.commit()

use(alpha)
mine = check(client.post("/events/subscriptions", json={"id": "alpha_sub", "project_id": "alpha",
                                                        "display_name": "All alpha"}), "alpha subscribes in alpha", 201)
truth(mine["project_id"] == "alpha", "the subscription records alpha", mine)
check(client.post("/events/subscriptions", json={"id": "sneak", "project_id": "beta", "display_name": "Sneak"}),
      "alpha cannot subscribe in beta", 403)
use(alpha_viewer)
check(client.post("/events/subscriptions", json={"id": "viewer_sub", "project_id": "alpha", "display_name": "V"}),
      "a viewer cannot subscribe", 403)
use(beta)
check(client.post("/events/subscriptions", json={"id": "beta_sub", "project_id": "beta", "display_name": "Beta"}),
      "beta subscribes in beta", 201)

use(alpha)
listed = check(client.get("/events/subscriptions"), "alpha lists subscriptions")
truth([row["id"] for row in listed["subscriptions"]] == ["alpha_sub"], "alpha lists only its own", listed)
matched = check(client.post("/events/subscriptions/alpha_sub/evaluate"), "alpha evaluates its subscription")
titles = [event["title"] for event in matched["events"]]
truth(titles == ["Alpha load failed"], "an unfiltered subscription matches only alpha's events", titles)
check(client.post("/events/subscriptions/beta_sub/evaluate"), "alpha cannot evaluate beta's subscription", 403)
refused = check(client.post("/events/subscriptions/legacy_sub/evaluate"), "alpha cannot evaluate an unassigned one", 403)
truth("not assigned" in refused.get("detail", ""), "the refusal says why", refused)
check(client.post("/events/subscriptions/legacy_sub/project", json={"project_id": "alpha"}),
      "alpha cannot claim an unassigned subscription", 403)
check(client.post("/events/subscriptions/missing/evaluate"), "a missing subscription is 404", 404)

use(alpha_viewer)
check(client.post("/events/subscriptions/alpha_sub/evaluate"), "a viewer evaluates alpha's subscription")
check(client.post("/events/subscriptions/alpha_sub/project", json={"project_id": "alpha"}),
      "a viewer cannot move a subscription", 403)

use(admin)
everything = check(client.get("/events/subscriptions"), "the admin lists every subscription")
truth({row["id"] for row in everything["subscriptions"]} == {"alpha_sub", "beta_sub", "legacy_sub"}, "all three",
      everything)
legacy = check(client.post("/events/subscriptions/legacy_sub/evaluate"), "the admin evaluates the legacy one")
truth(legacy["match_count"] == 2, "an unassigned subscription still matches every project for the admin", legacy)
moved = check(client.post("/events/subscriptions/legacy_sub/project", json={"project_id": "alpha"}),
              "the admin assigns it to alpha")
truth(moved["project_id"] == "alpha", "it is alpha's now", moved)
use(alpha)
assigned = check(client.post("/events/subscriptions/legacy_sub/evaluate"), "alpha evaluates it once assigned")
truth(assigned["match_count"] == 1, "it now matches only alpha's events", assigned)
with SessionLocal() as db:
    audit = {row.event_type: row.actor for row in db.query(models_action.AuditLog)
             .filter(models_action.AuditLog.event_type.like("platform.event_subscription.%")).all()
             if row.subject_id in {"alpha_sub", "legacy_sub"}}
    truth(audit == {"platform.event_subscription.created": "alpha-user",
                    "platform.event_subscription.project_assigned": "platform-admin"},
          "audits name the caller", audit)

app.dependency_overrides.clear()
print(f"Event subscription project scope verified: {passed} checks.")
