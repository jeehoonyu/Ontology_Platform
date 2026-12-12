"""The developer toolchain belongs to projects, and only a project's principals reach it.

Code repositories, code workspaces, code workbooks and dev-toolchain compute modules had
no project, so any caller with `edit` listed every tenant's repositories, read their files
and commits, committed to them, merged them, ran every code workbook and started every
compute module. audit_tenant_orphans named all four when the census opened. Each root now
carries `project_id`, and branches, files, commits, protection, pull requests, workbook
runs and module functions are reached through it. Rows made before that have none, and
only a principal who holds every project reaches them until one is assigned (migration
0053, as automations did in 0052).

The same change closes three ways around branch protection: an approval is recorded for
the caller only and never for a pull request's own author, a protected branch takes no
direct file write or commit, and an approved pull request opens the merge gate for its
own branch only.

Run from the repository root:  python oms/test_dev_toolchain_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'dev_toolchain_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import dev_toolchain, models_action, production_auth  # noqa: E402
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


ORG = "dt-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_runner = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"],
                                         ["view", "edit", "execute", "export"],
                                         organization_id=ORG, project_ids=["alpha"])
alpha_lead = production_auth.Principal("alpha-lead", "Alpha lead", None, ["administrator"],
                                       ["view", "edit", "execute", "export", "administer"],
                                       organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Dev Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"{project} project", 201)

# --- repositories: created in a project, seen only from it --------------------------------
use(alpha)
repo = check(client.post("/code-repositories", json={"id": "alpha-repo", "display_name": "Alpha transforms",
                                                     "project_id": "alpha"}), "alpha creates a repository", 201)
truth(repo["project_id"] == "alpha", "the repository reports its project", repo)
check(client.post("/code-repositories", json={"id": "stray", "display_name": "Stray", "project_id": "beta"}),
      "alpha cannot create a repository in beta", 403)
check(client.post("/code-repositories", json={"id": "bad", "display_name": "Bad", "project_id": "../beta"}),
      "a project id that is not a name is refused", 422)
check(client.post("/code-repositories/alpha-repo/branches", json={"name": "feat"}), "alpha branches", 201)
check(client.put("/code-repositories/alpha-repo/files", json={"branch": "feat", "path": "a.py", "content": "a=1"}),
      "alpha writes a file")
commit = check(client.post("/code-repositories/alpha-repo/commits",
                           json={"branch": "feat", "message": "add a", "author": "someone-else"}),
               "alpha commits", 201)
truth(commit["author"] == "alpha-editor", "a commit's author is the caller, not the request's field", commit)

use(beta)
check(client.post("/code-repositories", json={"id": "beta-repo", "display_name": "Beta payroll",
                                              "project_id": "beta"}), "beta creates a repository", 201)
check(client.put("/code-repositories/beta-repo/files", json={"path": "secret.py", "content": "pay=1"}),
      "beta writes a file")
listed = {row["id"] for row in check(client.get("/code-repositories"), "beta lists repositories")}
truth(listed == {"beta-repo"}, "beta sees only its own repository", listed)

use(alpha)
listed = {row["id"] for row in check(client.get("/code-repositories"), "alpha lists repositories")}
truth(listed == {"alpha-repo"}, "alpha sees only its own repository", listed)
for method, path, body in (
    ("get", "/code-repositories/beta-repo", None),
    ("get", "/code-repositories/beta-repo/branches", None),
    ("get", "/code-repositories/beta-repo/files", None),
    ("get", "/code-repositories/beta-repo/commits", None),
    ("get", "/code-repositories/beta-repo/branch-protection", None),
    ("get", "/code-repositories/beta-repo/pull-requests", None),
    ("post", "/code-repositories/beta-repo/branches", {"name": "x"}),
    ("put", "/code-repositories/beta-repo/files", {"path": "secret.py", "content": "pay=0"}),
    ("post", "/code-repositories/beta-repo/commits", {"message": "x"}),
    ("post", "/code-repositories/beta-repo/checks/run", None),
    ("post", "/code-repositories/beta-repo/merge?branch=master", None),
    ("post", "/code-repositories/beta-repo/pull-requests", {"title": "x", "source_branch": "master"}),
    ("post", "/code-repositories/beta-repo/project", {"project_id": "alpha"}),
):
    kwargs = {"json": body} if body is not None else {}
    check(getattr(client, method)(path, **kwargs), f"alpha cannot {method} {path}", 403)
use(beta)
files = check(client.get("/code-repositories/beta-repo/files"), "beta reads its files")
truth(files[0]["content"] == "pay=1", "beta's file is untouched", files)

# --- branch protection is the project administrator's to change ---------------------------
use(alpha)
check(client.put("/code-repositories/alpha-repo/branch-protection", json={"branch": "master", "required_approvals": 0}),
      "an editor cannot change branch protection", 403)
use(alpha_lead)
check(client.put("/code-repositories/alpha-repo/branch-protection", json={"branch": "master", "required_approvals": 1}),
      "the project administrator protects master")

# --- a protected branch changes only through an approved pull request ---------------------
use(alpha)
check(client.put("/code-repositories/alpha-repo/files", json={"branch": "master", "path": "a.py", "content": "x"}),
      "no direct file write onto a protected branch", 409)
check(client.put("/code-repositories/alpha-repo/files", json={"path": "a.py", "content": "x"}),
      "no direct file write onto the protected default branch", 409)
check(client.post("/code-repositories/alpha-repo/commits", json={"branch": "master", "message": "sneak"}),
      "no direct commit onto a protected branch", 409)
pr = check(client.post("/code-repositories/alpha-repo/pull-requests",
                       json={"id": "pr-feat", "title": "Add a", "source_branch": "feat", "author": "alpha-lead"}),
           "alpha opens a pull request", 201)
truth(pr["author"] == "alpha-editor", "a pull request's author is the caller", pr)
check(client.post("/code-repositories/alpha-repo/pull-requests/pr-feat/approve", json={}),
      "the author cannot approve their own pull request", 409)
check(client.post("/code-repositories/alpha-repo/pull-requests/pr-feat/approve", json={"reviewer": "alpha-lead"}),
      "the author cannot record an approval in someone else's name", 403)
use(beta)
check(client.post("/code-repositories/alpha-repo/pull-requests/pr-feat/approve", json={}),
      "another project cannot approve it", 403)
use(alpha_lead)
check(client.post("/code-repositories/alpha-repo/pull-requests/pr-feat/approve", json={"reviewer": "someone"}),
      "a reviewer cannot approve in another name", 403)
approved = check(client.post("/code-repositories/alpha-repo/pull-requests/pr-feat/approve", json={}),
                 "the lead approves")
truth(approved["approvals"] == ["alpha-lead"], "the approval is recorded for the caller", approved)

use(alpha)
check(client.post("/code-repositories/alpha-repo/branches", json={"name": "sneaky"}), "alpha branches again", 201)
check(client.put("/code-repositories/alpha-repo/files", json={"branch": "sneaky", "path": "evil.py", "content": "x"}),
      "alpha writes an unreviewed file")
check(client.post("/code-repositories/alpha-repo/merge", params={"branch": "sneaky", "pull_request_id": "pr-feat"}),
      "an approved pull request does not open the gate for another branch", 409)
merged = check(client.post("/code-repositories/alpha-repo/merge", params={"branch": "feat", "pull_request_id": "pr-feat"}),
               "the approved branch merges")
truth(merged["pull_request_id"] == "pr-feat", "the merge names its pull request", merged)
check(client.post("/code-repositories/alpha-repo/merge", params={"branch": "feat", "pull_request_id": "pr-feat"}),
      "a merged pull request opens the gate no second time", 409)
master_paths = {row["path"] for row in check(client.get("/code-repositories/alpha-repo/files",
                                                         params={"branch": "master"}), "master files")}
truth(master_paths == {"a.py"}, "only the reviewed file reached master", master_paths)

# --- workspaces ---------------------------------------------------------------------------
check(client.post("/code-workspaces", json={"id": "ws-beta-code", "display_name": "Peek", "project_id": "alpha",
                                            "repository_id": "beta-repo"}),
      "a workspace cannot open another project's repository", 403)
ws = check(client.post("/code-workspaces", json={"id": "alpha-ws", "display_name": "Alpha IDE", "project_id": "alpha",
                                                 "repository_id": "alpha-repo"}), "alpha opens a workspace", 201)
truth(ws["project_id"] == "alpha", "the workspace reports its project", ws)
use(beta)
check(client.post("/code-workspaces", json={"id": "beta-ws", "display_name": "Beta IDE", "project_id": "beta"}),
      "beta opens a workspace", 201)
listed = {row["id"] for row in check(client.get("/code-workspaces"), "beta lists workspaces")}
truth(listed == {"beta-ws"}, "beta sees only its own workspace", listed)
check(client.get("/code-workspaces/alpha-ws"), "beta cannot read alpha's workspace", 403)
check(client.post("/code-workspaces/alpha-ws/status", json={"status": "stopped"}),
      "beta cannot stop alpha's workspace", 403)

# --- code workbooks: run needs execute ----------------------------------------------------
use(alpha)
wb = check(client.post("/code-workbooks", json={"id": "alpha-wb", "display_name": "Alpha DAG", "project_id": "alpha",
                                                "nodes": [{"id": "n1", "name": "load", "code": "x=1"}]}),
           "alpha creates a code workbook", 201)
truth(wb["project_id"] == "alpha", "the workbook reports its project", wb)
check(client.post("/code-workbooks/alpha-wb/run"), "an editor without execute cannot run it", 403)
use(alpha_runner)
run = check(client.post("/code-workbooks/alpha-wb/run"), "an operator runs it")
truth(run["status"] == "COMPLETED", "the run completes", run)
use(beta)
check(client.get("/code-workbooks/alpha-wb"), "beta cannot read alpha's workbook", 403)
check(client.post("/code-workbooks/alpha-wb/run"), "beta cannot run alpha's workbook", 403)
truth(check(client.get("/code-workbooks"), "beta lists workbooks") == [], "beta sees no workbooks")

# --- compute modules: lifecycle needs execute ---------------------------------------------
use(alpha)
cm = check(client.post("/devtools/compute-modules", json={"id": "alpha-cm", "display_name": "Alpha scorer",
                                                          "project_id": "alpha"}), "alpha creates a module", 201)
truth(cm["project_id"] == "alpha", "the module reports its project", cm)
check(client.post("/devtools/compute-modules/alpha-cm/functions", json={"name": "score"}),
      "alpha registers a function", 201)
check(client.post("/devtools/compute-modules/alpha-cm/lifecycle", json={"action": "start"}),
      "an editor without execute cannot start it", 403)
use(alpha_runner)
started = check(client.post("/devtools/compute-modules/alpha-cm/lifecycle", json={"action": "start"}),
                "an operator starts it")
truth(started["status"] == "Running", "the module runs", started)
use(beta)
for method, path, body in (
    ("get", "/devtools/compute-modules/alpha-cm", None),
    ("get", "/devtools/compute-modules/alpha-cm/functions", None),
    ("get", "/devtools/compute-modules/alpha-cm/status", None),
    ("post", "/devtools/compute-modules/alpha-cm/functions", {"name": "leak"}),
    ("post", "/devtools/compute-modules/alpha-cm/lifecycle", {"action": "stop"}),
):
    kwargs = {"json": body} if body is not None else {}
    check(getattr(client, method)(path, **kwargs), f"beta cannot {method} {path}", 403)
truth(check(client.get("/devtools/compute-modules"), "beta lists modules") == [], "beta sees no modules")

# --- rows made before projects stay unassigned until one is given -------------------------
with SessionLocal() as db:
    db.add(dev_toolchain.CodeRepository(id="legacy-repo", display_name="Legacy", language="python",
                                        template="transforms", default_branch="master", created_at=1, updated_at=1))
    db.add(dev_toolchain.CodeWorkspace(id="legacy-ws", display_name="Legacy IDE", kind="vscode", status="running",
                                       packages=[], created_at=1, updated_at=1))
    db.add(dev_toolchain.CodeWorkbook(id="legacy-wb", display_name="Legacy DAG", language="python", environment={},
                                      nodes=[], created_at=1, updated_at=1))
    db.add(dev_toolchain.ComputeModuleDef(id="legacy-cm", display_name="Legacy module", namespace="default",
                                          language="python", status="Stopped", replicas=0, created_at=1, updated_at=1))
    db.commit()

use(alpha)
for path, kind in (("/code-repositories/legacy-repo", "repository"), ("/code-workspaces/legacy-ws", "workspace"),
                   ("/code-workbooks/legacy-wb", "code workbook"), ("/devtools/compute-modules/legacy-cm", "compute module")):
    refused = check(client.get(path), f"alpha cannot read an unassigned {kind}", 403)
    truth("not assigned to a project" in refused["detail"], f"the unassigned {kind} says why", refused)
truth("legacy-repo" not in {row["id"] for row in check(client.get("/code-repositories"), "alpha lists again")},
      "an unassigned repository falls out of a scoped list")
check(client.post("/code-repositories/alpha-repo/project", json={"project_id": "beta"}),
      "alpha cannot move its repository into beta", 403)

use(admin)
truth({"legacy-repo", "alpha-repo", "beta-repo"} <= {row["id"] for row in check(client.get("/code-repositories"),
                                                                                  "admin lists repositories")},
      "a principal holding every project sees the unassigned repository")
for path in ("/code-repositories/legacy-repo/project", "/code-workspaces/legacy-ws/project",
             "/code-workbooks/legacy-wb/project", "/devtools/compute-modules/legacy-cm/project"):
    moved = check(client.post(path, json={"project_id": "alpha"}), f"admin assigns {path}")
    truth(moved["project_id"] == "alpha", f"{path} now reports alpha", moved)
use(alpha)
check(client.get("/code-repositories/legacy-repo"), "alpha reads the repository once it is assigned")
check(client.get("/devtools/compute-modules/legacy-cm/status"), "alpha reads the module once it is assigned")

with SessionLocal() as db:
    assigned = (db.query(models_action.AuditLog)
                .filter(models_action.AuditLog.event_type == "devtoolchain.repository.project_assigned",
                        models_action.AuditLog.subject_id == "legacy-repo").one())
    truth(assigned.actor == "platform-admin" and assigned.payload == {"from": None, "to": "alpha", "project_id": "alpha"},
          "the assignment is audited with who and where from", (assigned.actor, assigned.payload))
    created = (db.query(models_action.AuditLog)
               .filter(models_action.AuditLog.event_type == "devtoolchain.repository.created",
                       models_action.AuditLog.subject_id == "alpha-repo").one())
    truth(created.actor == "alpha-editor" and created.payload.get("project_id") == "alpha",
          "creation is audited under the caller with its project", (created.actor, created.payload))

app.dependency_overrides.clear()
print(f"Dev toolchain project scope verified: {passed} checks.")
