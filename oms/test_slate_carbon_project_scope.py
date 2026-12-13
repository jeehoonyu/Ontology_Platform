"""Slate apps and Carbon workspaces belong to projects, and only a project's principals reach them.

Neither had a project. Every Slate route except render and event asked for no principal at
all, so anyone could list, read, rewrite, publish, restore and delete every tenant's Slate
apps, and the runtime's dependency graph, resolve and run-query opened any app by id. Any
viewer could list every Carbon workspace, and a workspace could name another project's Slate
app and show its title to everyone who opened it. Both now carry `project_id`; Slate app
versions reach theirs through the app. Rows made before that have none, and only a principal
who holds every project reaches them until one is assigned (migration 0054).

Run from the repository root:  python oms/test_slate_carbon_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'slate_carbon_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import apps, models_action, production_auth  # noqa: E402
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


ORG = "sc-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])
alpha_publisher = production_auth.Principal("alpha-publisher", "Alpha publisher", None, ["publisher"],
                                            ["view", "edit", "publish", "restore", "export"],
                                            organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])
both = production_auth.Principal("both-editor", "Both", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["alpha", "beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Slate Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

# --- Slate apps are created in a project the caller can edit --------------------------------
use(alpha)
made = check(client.post("/apps/slate", json={"id": "alpha-app", "project_id": "alpha", "display_name": "Alpha app",
                                              "actor": "someone-else"}), "alpha makes an app in alpha")
truth(made["project_id"] == "alpha", "the app records its project", made)
check(client.post("/apps/slate", json={"id": "sneak", "project_id": "beta", "display_name": "Sneak"}),
      "alpha cannot make an app in beta", 403)
check(client.post("/apps/slate", json={"id": "bad", "project_id": "../beta", "display_name": "Bad"}),
      "a malformed project id is refused", 422)
use(alpha_viewer)
check(client.post("/apps/slate", json={"id": "viewer-app", "project_id": "alpha", "display_name": "V"}),
      "a viewer cannot make an app", 403)
use(beta)
check(client.post("/apps/slate", json={"id": "beta-app", "project_id": "beta", "display_name": "Beta app"}),
      "beta makes an app in beta")

with SessionLocal() as db:
    db.add(apps.SlateApp(id="legacy-app", display_name="Legacy app", queries={}, widgets={}, functions={},
                         created_at=1, updated_at=1))
    db.add(apps.CarbonWorkspace(id="legacy-hub", display_name="Legacy hub", module_ids=[], navigation={},
                                created_at=1, updated_at=1))
    db.commit()

# --- Lists show only the caller's projects --------------------------------------------------
use(alpha)
listed = {row["id"] for row in check(client.get("/apps/slate"), "alpha lists apps")}
truth(listed == {"alpha-app"}, "alpha sees only alpha's app, not beta's or the unassigned one", listed)
use(beta)
listed = {row["id"] for row in check(client.get("/apps/slate"), "beta lists apps")}
truth(listed == {"beta-app"}, "beta sees only beta's app", listed)
use(admin)
listed = {row["id"] for row in check(client.get("/apps/slate"), "the administrator lists apps")}
truth({"alpha-app", "beta-app", "legacy-app"} <= listed, "a principal holding every project sees them all", listed)

# --- Every route on another project's app is refused ----------------------------------------
use(beta)
for method, path, body in (
    ("get", "/apps/slate/alpha-app", None),
    ("patch", "/apps/slate/alpha-app", {"display_name": "stolen"}),
    ("delete", "/apps/slate/alpha-app", None),
    ("post", "/apps/slate/alpha-app/publish", {}),
    ("get", "/apps/slate/alpha-app/versions", None),
    ("get", "/apps/slate/alpha-app/dependencies", None),
    ("post", "/apps/slate/alpha-app/resolve", {"state": {}}),
    ("post", "/apps/slate/alpha-app/run-query/anything", {"state": {}}),
    ("post", "/apps/slate/alpha-app/render", {"state": {}}),
    ("post", "/apps/slate/alpha-app/event", {"state": {}, "events": []}),
    ("post", "/apps/slate/alpha-app/project", {"project_id": "beta"}),
):
    call = getattr(client, method)
    response = call(path, json=body) if body is not None else call(path)
    truth(response.status_code == 403, f"beta is refused {method.upper()} {path}", response.text[:300])
for path in ("/apps/slate/legacy-app", "/apps/slate/legacy-app/dependencies"):
    use(alpha)
    response = client.get(path)
    truth(response.status_code == 403 and "not assigned to a project" in response.text,
          f"an unassigned app is refused to a one-project caller at {path}", response.text[:300])

# --- Within the project, each act needs its own permission ----------------------------------
use(alpha_viewer)
check(client.get("/apps/slate/alpha-app"), "alpha's viewer reads the app")
check(client.patch("/apps/slate/alpha-app", json={"display_name": "Edited"}), "a viewer cannot edit", 403)
use(alpha)
edited = check(client.patch("/apps/slate/alpha-app", json={"display_name": "Edited", "actor": "someone-else"}),
               "alpha's editor edits the app")
truth(edited["display_name"] == "Edited", "the edit landed", edited)
check(client.post("/apps/slate/alpha-app/publish", json={}), "an editor cannot publish", 403)
use(alpha_publisher)
version = check(client.post("/apps/slate/alpha-app/publish", json={"note": "v1", "actor": "someone-else"}),
                "alpha's publisher publishes")
truth(version["actor"] == "alpha-publisher", "the version names the caller, not the body's actor", version)
use(alpha)
check(client.post(f"/apps/slate/alpha-app/versions/{version['id']}/restore", json={}),
      "an editor cannot restore", 403)
use(alpha_publisher)
check(client.post(f"/apps/slate/alpha-app/versions/{version['id']}/restore", json={}),
      "alpha's publisher restores")

with SessionLocal() as db:
    actors = {row.event_type: row.actor for row in db.query(models_action.AuditLog)
              .filter(models_action.AuditLog.subject_id == "alpha-app").all()}
truth(actors.get("apps.slate.created") == "alpha-editor", "the creation is audited to the caller", actors)
truth(actors.get("apps.slate.updated") == "alpha-editor", "the edit is audited to the caller", actors)
truth(actors.get("apps.slate.published") == "alpha-publisher", "the publish is audited to the caller", actors)
truth(actors.get("apps.slate.version_restored") == "alpha-publisher", "the restore is audited to the caller", actors)
truth("someone-else" not in actors.values(), "no audit row takes the actor from the body", actors)

# --- Assigning a project --------------------------------------------------------------------
use(alpha)
check(client.post("/apps/slate/legacy-app/project", json={"project_id": "alpha"}),
      "a one-project caller cannot claim an unassigned app", 403)
check(client.post("/apps/slate/alpha-app/project", json={"project_id": "beta"}),
      "alpha cannot move its app into a project it cannot edit", 403)
use(admin)
moved = check(client.post("/apps/slate/legacy-app/project", json={"project_id": "alpha"}),
              "the administrator assigns the unassigned app to alpha")
truth(moved["project_id"] == "alpha", "the app now belongs to alpha", moved)
use(alpha)
check(client.get("/apps/slate/legacy-app"), "alpha now reaches the assigned app")
with SessionLocal() as db:
    assigned = (db.query(models_action.AuditLog)
                .filter(models_action.AuditLog.event_type == "apps.slate.project_assigned").all())
truth(len(assigned) == 1 and assigned[0].payload.get("from") is None and assigned[0].payload.get("to") == "alpha"
      and assigned[0].actor == "platform-admin", "the assignment is audited from nothing to alpha by the caller",
      [(row.actor, row.payload) for row in assigned])

# --- Carbon workspaces ----------------------------------------------------------------------
use(alpha)
hub = check(client.post("/apps/carbon", json={"id": "alpha-hub", "project_id": "alpha", "display_name": "Alpha hub",
                                              "module_ids": ["alpha-app"]}), "alpha makes a workspace over its app")
truth(hub["project_id"] == "alpha", "the workspace records its project", hub)
check(client.post("/apps/carbon", json={"id": "spy-hub", "project_id": "alpha", "display_name": "Spy",
                                        "module_ids": ["beta-app"]}),
      "alpha cannot bundle beta's app into a workspace", 403)
check(client.post("/apps/carbon", json={"id": "beta-side", "project_id": "beta", "display_name": "B"}),
      "alpha cannot make a workspace in beta", 403)
use(both)
check(client.post("/apps/carbon", json={"id": "mixed-hub", "project_id": "alpha", "display_name": "Mixed",
                                        "module_ids": ["alpha-app", "beta-app"]}),
      "a caller in both projects may bundle both apps")

use(alpha)
listed = {row["id"] for row in check(client.get("/apps/carbon"), "alpha lists workspaces")}
truth(listed == {"alpha-hub", "mixed-hub"}, "alpha lists alpha's workspaces only", listed)
use(beta)
truth(check(client.get("/apps/carbon"), "beta lists workspaces") == [], "beta lists none of alpha's", None)
for method, path, body in (
    ("get", "/apps/carbon/alpha-hub", None),
    ("get", "/apps/carbon/alpha-hub/resolve", None),
    ("get", "/apps/carbon/alpha-hub/render", None),
    ("post", "/apps/carbon/alpha-hub/open/alpha-app", {"state": {}}),
    ("post", "/apps/carbon/alpha-hub/navigate", {"from_module_id": "alpha-app", "to_module_id": "alpha-app"}),
    ("post", "/apps/carbon/alpha-hub/project", {"project_id": "beta"}),
):
    call = getattr(client, method)
    response = call(path, json=body) if body is not None else call(path)
    truth(response.status_code == 403, f"beta is refused {method.upper()} {path}", response.text[:300])
use(alpha)
response = client.get("/apps/carbon/legacy-hub")
truth(response.status_code == 403 and "not assigned to a project" in response.text,
      "an unassigned workspace is refused to a one-project caller", response.text[:300])

resolved = check(client.get("/apps/carbon/alpha-hub/resolve"), "alpha resolves its workspace")
truth(resolved["modules"][0]["kind"] == "slate" and resolved["modules"][0]["display_name"] == "Edited",
      "the workspace resolves alpha's own app", resolved)
opened = check(client.post("/apps/carbon/alpha-hub/open/alpha-app", json={"state": {}}), "alpha opens its app")
truth(opened["kind"] == "slate", "the app opens inside the workspace", opened)
# The mixed workspace names beta's app, which alpha cannot see: it must not show its title.
response = client.get("/apps/carbon/mixed-hub/resolve")
truth(response.status_code == 403 and "Beta app" not in response.text,
      "a workspace naming another project's app does not show alpha that app", response.text[:300])
response = client.post("/apps/carbon/mixed-hub/open/beta-app", json={"state": {}})
truth(response.status_code == 403 and "Beta app" not in response.text,
      "alpha cannot open beta's app through a shared workspace", response.text[:300])

use(admin)
check(client.post("/apps/carbon/legacy-hub/project", json={"project_id": "alpha"}), "the administrator assigns the hub")
use(alpha)
check(client.get("/apps/carbon/legacy-hub"), "alpha now reaches the assigned workspace")

# --- Delete ---------------------------------------------------------------------------------
use(beta)
check(client.delete("/apps/slate/alpha-app"), "beta cannot delete alpha's app", 403)
use(alpha)
check(client.delete("/apps/slate/legacy-app"), "alpha deletes its assigned app")
check(client.get("/apps/slate/legacy-app"), "the deleted app is gone", 404)

app.dependency_overrides.pop(production_auth.current_principal, None)
print(f"Slate and Carbon project scope verified: {passed} checks passed.")
