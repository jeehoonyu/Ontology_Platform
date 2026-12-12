"""AIP threads belong to projects, and only a project's principals reach them.

A thread had no project and its read routes named no caller. Anyone listed and read every
tenant's prompts, document snippets and the answers they got; anyone holding `edit` appended
messages to any thread; and the thread's owner and the audit actor were whatever the request
body said. A thread now carries `project_id`, its owner is the caller who starts it, and a
thread started before that has none and is reachable only by a principal who holds every
project until it is assigned (migration 0058).

Run from the repository root:  python oms/test_thread_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'thread_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, models_action, production_auth  # noqa: E402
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


ORG = "thread-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Thread Org"}), "organization", 201)
for project in ("alpha", "beta", "gamma"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

# --- Starting threads -------------------------------------------------------------------------
use(alpha)
mine = check(client.post("/threads", json={"title": "Alpha pump outage", "project_id": "alpha", "owner": "someone-else"}),
             "alpha starts a thread in alpha")
truth(mine["project_id"] == "alpha", "the thread records its project", mine)
truth(mine["owner"] == "alpha-editor", "the owner is the caller, not the body", mine)
check(client.post("/threads", json={"title": "Sneak", "project_id": "beta"}), "alpha cannot start a thread in beta", 403)
check(client.post("/threads", json={"title": "Bad", "project_id": "bad id"}), "a malformed project is refused", 422)
use(beta)
theirs = check(client.post("/threads", json={"title": "Beta acquisition", "project_id": "beta"}), "beta starts a thread")
check(client.post(f"/threads/{theirs['id']}/messages", json={"role": "user", "content": "Price the merger quietly"}),
      "beta writes in its thread")

with SessionLocal() as db:
    db.add(models.AIPThread(id="legacy-thread", title="Legacy", owner="system", resources=[], messages=[],
                            created_at=1, updated_at=1))
    db.commit()

# --- Beta's thread stays out of alpha's reach ------------------------------------------------------
use(alpha)
listed = {row["id"] for row in check(client.get("/threads"), "alpha lists threads")}
truth(listed == {mine["id"]}, "alpha lists only alpha's thread, not beta's or the unassigned one", listed)
check(client.get(f"/threads/{theirs['id']}"), "alpha cannot read beta's thread", 403)
check(client.get("/threads/legacy-thread"), "alpha cannot read the unassigned thread", 403)
check(client.get("/threads/missing"), "a missing thread is 404", 404)
check(client.post(f"/threads/{theirs['id']}/messages", json={"role": "user", "content": "hello"}),
      "alpha cannot write in beta's thread", 403)
check(client.post("/threads/legacy-thread/messages", json={"role": "user", "content": "hello"}),
      "alpha cannot write in the unassigned thread", 403)
answered = check(client.post(f"/threads/{mine['id']}/messages", json={"role": "user", "content": "What broke?"}),
                 "alpha writes in its own thread")
truth([m["role"] for m in answered["messages"]] == ["user", "assistant"], "AIP answers in alpha's thread", answered["messages"])

use(alpha_viewer)
check(client.get(f"/threads/{mine['id']}"), "a viewer of alpha reads alpha's thread")
check(client.post(f"/threads/{mine['id']}/messages", json={"role": "user", "content": "hi"}),
      "a viewer of alpha cannot write in it", 403)
check(client.post("/threads", json={"title": "x", "project_id": "alpha"}), "a viewer of alpha cannot start one", 403)

# --- The unassigned thread: every-project principals only, until assigned --------------------------
use(admin)
check(client.get("/threads/legacy-thread"), "a principal holding every project reads the unassigned thread")
truth("legacy-thread" in {row["id"] for row in check(client.get("/threads"), "the admin lists threads")},
      "the admin's list includes the unassigned thread")
use(alpha)
check(client.post("/threads/legacy-thread/project", json={"project_id": "alpha"}), "alpha cannot claim it", 403)
check(client.post(f"/threads/{mine['id']}/project", json={"project_id": "beta"}), "alpha cannot move its thread into beta", 403)
use(admin)
moved = check(client.post("/threads/legacy-thread/project", json={"project_id": "gamma"}), "the admin assigns it to gamma")
truth(moved["project_id"] == "gamma", "the thread now belongs to gamma", moved)
use(alpha)
check(client.get("/threads/legacy-thread"), "alpha still cannot read it in gamma", 403)

# --- Audit records the caller ---------------------------------------------------------------------
with SessionLocal() as db:
    rows = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type.like("aip.thread.%")).all()
    actors = {row.actor for row in rows}
    truth("someone-else" not in actors and "user" not in actors, "no audit row names a body-supplied actor or a role", actors)
    created = next(row for row in rows if row.event_type == "aip.thread.created" and row.subject_id == mine["id"])
    truth(created.actor == "alpha-editor", "the creation audit names alpha", created.actor)
    assigned = next(row for row in rows if row.event_type == "aip.thread.project_assigned")
    truth(assigned.actor == "platform-admin" and assigned.payload == {"from": None, "to": "gamma", "project_id": "gamma"},
          "the assignment audit names the admin and both projects", assigned.payload)

app.dependency_overrides.clear()
print(f"Thread project scope verified: {passed} checks passed.")
