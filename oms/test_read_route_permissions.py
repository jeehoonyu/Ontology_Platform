"""Read routes that took no caller now need one with the right permission.

A handful of read routes took no caller at all: the event-consistency, project-validate,
readiness and UI-state validation reports, Cipher's channel list and the policy list. They now
need `view`, and the record of policy decisions, which names who was allowed or refused what,
needs `administer`.

Run from the repository root:  python oms/test_read_route_permissions.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'read_route_permissions.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import production_auth  # noqa: E402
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
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


admin = production_auth.Principal("la-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="la-org", project_ids=["*"])
viewer = production_auth.Principal("la-viewer", "Viewer", None, ["viewer"], ["view"],
                                   organization_id="la-org", project_ids=["alpha"])
nobody = production_auth.Principal("la-nobody", "Nobody", None, [], [],
                                   organization_id="la-org", project_ids=["alpha"])

use(admin)
ok(client.post("/tenancy/organizations", json={"id": "la-org", "display_name": "Legacy Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "la-org",
                                              "display_name": project_id}), f"project {project_id}", 201)

# --- read routes that took no caller ------------------------------------------------------
routes = ["/system/event-consistency", "/project/validate", "/project/readiness",
          "/ui-state/validation", "/cipher/channels", "/policies"]
use(nobody)
for route in routes:
    ok(client.get(route), f"{route} refuses a caller without view", 403)
use(viewer)
for route in routes:
    response = client.get(route)
    check(response.status_code != 403, f"{route} answers a viewer", f"{response.status_code} {response.text[:300]}")
ok(client.get("/policies/decisions"), "a viewer cannot read the policy decision record", 403)
use(admin)
ok(client.get("/policies/decisions"), "an administrator reads the policy decision record")

app.dependency_overrides.clear()
print(f"read route permissions: {passed} checks passed")
