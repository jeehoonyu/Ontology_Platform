"""A staged MCP mutation belongs to the project it would write.

The MCP router asks `administer`, a role rather than a project grant, so administrators
scoped to different projects share it. A staged proposal had no project: any of them
listed every tenant's staged arguments, and committing one ran it with whoever committed.
A proposal now records the project it would write; staging needs `edit` there, the list
holds only proposals in projects the caller views, and committing needs `edit` there again.
A proposal staged before that has none and is reachable only by a principal who holds every
project (migration 0059).

Run from the repository root:  python oms/test_mcp_proposal_project_scope.py
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'mcp_proposal_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import mcp_tools, models, production_auth  # noqa: E402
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


ORG = "mcp-org"
UPSERT = "/mcp/tools/create_or_update_foundry_object_type/call"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-admin", "Alpha", None, ["administrator"], ["view", "edit", "administer"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["administrator"], ["view", "administer"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-admin", "Beta", None, ["administrator"], ["view", "edit", "administer"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "MCP Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

with SessionLocal() as db:
    now = int(time.time())
    db.add(models.ObjectType(id="BetaDeal", project_id="beta", display_name="Beta deal", description="",
                             properties={}, created_at=now, updated_at=now))
    db.add(mcp_tools.McpProposal(id="legacy-proposal", tool="create_or_update_foundry_object_type",
                                 arguments={"id": "Legacy"}, status="staged", created_at=1))
    db.commit()

# --- Staging ------------------------------------------------------------------------------------
use(alpha)
mine = check(client.post(UPSERT, json={"arguments": {"id": "AlphaPump", "project_id": "alpha", "display_name": "Pump"}}),
             "alpha stages a new type in alpha")
truth(mine["staged"] and mine["project_id"] == "alpha", "the proposal records alpha", mine)
check(client.post(UPSERT, json={"arguments": {"id": "Sneak", "project_id": "beta"}}),
      "alpha cannot stage a new type into beta", 403)
check(client.post(UPSERT, json={"arguments": {"id": "BetaDeal", "project_id": "alpha", "display_name": "Mine now"}}),
      "alpha cannot stage a rewrite of beta's existing type by naming alpha", 403)
use(beta)
theirs = check(client.post(UPSERT, json={"arguments": {"id": "BetaDeal", "display_name": "Merger target: Acme"}}),
               "beta stages a change to its own type")
truth(theirs["project_id"] == "beta", "an existing type's proposal belongs to the type's project", theirs)

# --- Listing and committing ----------------------------------------------------------------------
use(alpha)
listed = {row["id"] for row in check(client.get("/mcp/proposals"), "alpha lists proposals")}
truth(listed == {mine["proposal_id"]}, "alpha lists only alpha's proposal, not beta's arguments or the unassigned one", listed)
check(client.post(f"/mcp/proposals/{theirs['proposal_id']}/commit"), "alpha cannot commit beta's proposal", 403)
check(client.post("/mcp/proposals/legacy-proposal/commit"), "alpha cannot commit the unassigned proposal", 403)
check(client.post("/mcp/proposals/missing/commit"), "a missing proposal is 404", 404)

use(alpha_viewer)
truth({row["id"] for row in check(client.get("/mcp/proposals"), "a viewer of alpha lists")} == {mine["proposal_id"]},
      "a viewer of alpha sees alpha's proposal")
check(client.post(f"/mcp/proposals/{mine['proposal_id']}/commit"), "a viewer of alpha cannot commit it", 403)
check(client.post(UPSERT, json={"arguments": {"id": "ViewerType", "project_id": "alpha"}}),
      "a viewer of alpha cannot stage into alpha", 403)

use(alpha)
done = check(client.post(f"/mcp/proposals/{mine['proposal_id']}/commit"), "alpha commits its proposal")
truth(done["result"]["action"] == "created", "the commit created alpha's type", done)
with SessionLocal() as db:
    truth(db.get(models.ObjectType, "AlphaPump").project_id == "alpha", "the type landed in alpha")
    truth(db.get(models.ObjectType, "BetaDeal").display_name == "Beta deal", "beta's type is untouched until beta commits")

use(beta)
check(client.post(f"/mcp/proposals/{theirs['proposal_id']}/commit"), "beta commits its own proposal")

use(admin)
listed = {row["id"] for row in check(client.get("/mcp/proposals"), "the admin lists proposals")}
truth("legacy-proposal" in listed, "a principal holding every project sees the unassigned proposal", listed)
check(client.post("/mcp/proposals/legacy-proposal/commit"), "and may commit it")

app.dependency_overrides.clear()
print(f"MCP proposal project scope verified: {passed} checks passed.")
