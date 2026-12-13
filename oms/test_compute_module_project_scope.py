"""A compute module belongs to a project, and running one needs `execute` there.

The compute-module routes held no principal beyond the router's `execute` gate, a role
rather than a project grant: anyone past it listed every tenant's modules (image and
entrypoint included) and invoked or ran any of them. Now a module names its project,
registering one needs `edit` there, the list holds only the caller's projects, and invoking
or running one needs `execute` there. A module registered before migration 0063 has none and
is reachable only by a principal who holds every project, who can assign it.

Run from the repository root:  python oms/test_compute_module_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'compute_module_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import aip_extras, models_action, production_auth  # noqa: E402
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


ORG = "cm-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-user", "Alpha", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id=ORG, project_ids=["alpha"])
# Executes in beta, so it passes the router's `execute` gate, and is only an editor of alpha.
alpha_editor = production_auth.Principal("alpha-editor", "Alpha editor", None, ["operator"],
                                         ["view", "edit", "execute"], organization_id=ORG, project_ids=["beta"])
beta = production_auth.Principal("beta-user", "Beta", None, ["operator"], ["view", "edit", "execute"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "CM Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)
check(client.put("/tenancy/projects/alpha/members/alpha-editor",
                 json={"principal_id": "alpha-editor", "role": "editor"}), "alpha-editor edits alpha")

with SessionLocal() as db:
    db.add(aip_extras.ComputeModule(id="legacy_cm", display_name="Legacy", image="img:0", entrypoint="run",
                                    mode="interactive", status="running", created_at=1))
    db.commit()

MODULE = {"display_name": "Scorer", "image": "registry.local/scorer:1", "entrypoint": "score"}
RUN = {"records": [{"v": 1}, {"v": 2}], "spec": [{"op": "aggregate", "field": "v", "agg": "sum"}]}

use(alpha)
mine = check(client.post("/compute-modules", json={"id": "alpha_cm", "project_id": "alpha", **MODULE}),
             "alpha registers a module in alpha")
truth(mine["project_id"] == "alpha", "the module records alpha", mine)
check(client.post("/compute-modules", json={"id": "sneak", "project_id": "beta", **MODULE}),
      "alpha cannot register a module in beta", 403)
use(beta)
check(client.post("/compute-modules", json={"id": "beta_cm", "project_id": "beta", **MODULE,
                                            "image": "registry.local/beta-secret:7"}), "beta registers its own")

use(alpha)
listed = check(client.get("/compute-modules"), "alpha lists modules")
truth([row["id"] for row in listed] == ["alpha_cm"], "alpha lists only its own module", listed)
out = check(client.post("/compute-modules/alpha_cm/invoke", json={"input": {"x": 1}}), "alpha invokes its module")
truth(out["output"] == {"x": 1}, "the invoke echoes", out)
ran = check(client.post("/compute-modules/alpha_cm/run", json=RUN), "alpha runs its module")
truth(ran["result"] == 3, "the run sums", ran)
check(client.post("/compute-modules/beta_cm/invoke", json={"input": 1}), "alpha cannot invoke beta's module", 403)
check(client.post("/compute-modules/beta_cm/run", json=RUN), "alpha cannot run beta's module", 403)
refused = check(client.post("/compute-modules/legacy_cm/invoke", json={"input": 1}),
                "alpha cannot invoke an unassigned module", 403)
truth("not assigned" in refused.get("detail", ""), "the refusal says why", refused)
check(client.post("/compute-modules/legacy_cm/project", json={"project_id": "alpha"}),
      "alpha cannot claim an unassigned module", 403)
check(client.post("/compute-modules/missing/run", json=RUN), "a missing module is 404", 404)

use(alpha_editor)
check(client.post("/compute-modules/alpha_cm/invoke", json={"input": 1}),
      "an editor without execute on alpha cannot invoke", 403)
check(client.post("/compute-modules/alpha_cm/run", json=RUN), "nor run", 403)
check(client.post("/compute-modules", json={"id": "editor_cm", "project_id": "alpha", **MODULE}),
      "an editor of alpha may register a module there")

use(admin)
everything = check(client.get("/compute-modules"), "the admin lists every module")
truth({row["id"] for row in everything} == {"alpha_cm", "beta_cm", "legacy_cm", "editor_cm"}, "all four", everything)
check(client.post("/compute-modules/legacy_cm/invoke", json={"input": 1}), "the admin invokes the legacy module")
moved = check(client.post("/compute-modules/legacy_cm/project", json={"project_id": "alpha"}),
              "the admin assigns it to alpha")
truth(moved["project_id"] == "alpha", "it is alpha's now", moved)
use(alpha)
check(client.post("/compute-modules/legacy_cm/run", json=RUN), "alpha runs it once assigned")

with SessionLocal() as db:
    audit = [(row.event_type, row.actor) for row in db.query(models_action.AuditLog)
             .filter(models_action.AuditLog.subject_type == "compute_module").all()]
    truth(("compute_module.created", "alpha-user") in audit and ("compute_module.invoked", "alpha-user") in audit
          and ("compute_module.project_assigned", "platform-admin") in audit
          and all(actor != "system" for _, actor in audit), "audits name the caller", audit)

app.dependency_overrides.clear()
print(f"Compute module project scope verified: {passed} checks.")
