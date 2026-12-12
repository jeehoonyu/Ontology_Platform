"""Vertex control-panel settings belong to a project.

The control panel was one row for the whole instance: any editor in any project read and
rewrote every tenant's Vertex settings. Each project now has its own settings; reading them
needs `view` there and changing them needs `edit`. Each case below failed before the change.

Run from the repository root:  python oms/test_vertex_control_panel_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_panel_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models_action, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


ok(client.post("/tenancy/organizations", json={"id": "vp-org", "display_name": "Vertex Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "vp-org", "display_name": project_id}),
       f"project {project_id}", 201)
ok(client.put("/tenancy/projects/alpha/members/alpha-viewer", json={"principal_id": "alpha-viewer", "role": "viewer"}),
   "alpha-viewer views alpha")

ALPHA = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id="vp-org", project_ids=["alpha"])
VIEWER = production_auth.Principal("alpha-viewer", "Viewer", None, ["editor"], ["view", "edit"],
                                   organization_id="vp-org", project_ids=["beta"])

# The administrator sets beta's panel.
beta = ok(client.post("/vertex/control-panel/settings", json={"project_id": "beta", "settings": {"max_nodes": 50}}),
          "admin sets beta's panel")
check(beta["project_id"] == "beta" and beta["settings"] == {"max_nodes": 50}, "beta's settings", beta)

use(ALPHA)
try:
    mine = ok(client.post("/vertex/control-panel/settings", json={"project_id": "alpha", "settings": {"theme": "dark"}}),
              "alpha's editor sets alpha's panel")
    check(mine["settings"] == {"theme": "dark"}, "alpha's panel holds only alpha's settings", mine)
    merged = ok(client.post("/vertex/control-panel/settings", json={"project_id": "alpha", "settings": {"max_nodes": 9}}),
                "alpha's editor updates alpha's panel")
    check(merged["settings"] == {"theme": "dark", "max_nodes": 9}, "settings still merge", merged)
    ok(client.post("/vertex/control-panel/settings", json={"project_id": "beta", "settings": {"max_nodes": 1}}),
       "alpha's editor cannot change beta's panel", 403)
    ok(client.get("/vertex/control-panel/settings", params={"project_id": "beta"}), "nor read it", 403)
    ok(client.post("/vertex/control-panel/settings", json={"settings": {"x": 1}}),
       "nor change the default project's panel by omission", 403)
    check(ok(client.get("/vertex/control-panel/settings", params={"project_id": "alpha"}), "read alpha's panel")["settings"]
          == {"theme": "dark", "max_nodes": 9}, "alpha's panel reloads")
finally:
    use(None)

use(VIEWER)
try:
    check(ok(client.get("/vertex/control-panel/settings", params={"project_id": "alpha"}),
             "a viewer reads alpha's panel")["settings"]["theme"] == "dark", "the viewer sees alpha's settings")
    ok(client.post("/vertex/control-panel/settings", json={"project_id": "alpha", "settings": {"theme": "light"}}),
       "a viewer cannot change alpha's panel", 403)
finally:
    use(None)

check(ok(client.get("/vertex/control-panel/settings", params={"project_id": "beta"}), "admin reads beta")["settings"]
      == {"max_nodes": 50}, "beta's panel is untouched by alpha's changes")

with SessionLocal() as db:
    entries = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "vertex.control_panel.updated").all()
actors = sorted(e.actor for e in entries)
check(len(actors) == 3 and actors.count("alpha-editor") == 2, "each change is audited with who made it", actors)
check({e.payload["project_id"] for e in entries} == {"alpha", "beta"}, "each entry names its project",
      [e.payload for e in entries])

print(f"Vertex control panel project scope verified: {passed} checks.")
