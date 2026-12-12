"""Notepad documents and templates belong to a project, and only its principals reach them.

`NotepadDocument` and `NptTemplate` had no project: any caller listed every tenant's
documents and templates and read, rewrote, rendered, exported and instantiated them.
audit_tenant_orphans named `render_document` as a defect that could not be repaired
because there was no project to filter on. Each row now carries `project_id`; rows made
before that have none, and only a principal who holds every project reaches them until
one is assigned (migration 0051, as media sets did in 0048).
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'notepad_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models_action, notepad, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="np-org", project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id="np-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id="np-org", project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": "np-org", "display_name": "Notepad Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": "np-org", "display_name": project}),
          f"{project} project", 201)

# --- alpha writes a document and a template in its own project ----------------------------
use(alpha)
doc = check(client.post("/notepad/documents", json={
    "id": "alpha-doc", "title": "Alpha layoffs plan", "project_id": "alpha",
    "blocks": [{"type": "text", "content": "Confidential: cut 12 roles in March"}]}), "alpha creates a document", 201)
assert doc["project_id"] == "alpha", doc
check(client.post("/notepad/documents", json={"id": "stray", "title": "Stray", "project_id": "beta"}),
      "alpha cannot create a document in beta", 403)
tpl = check(client.post("/notepad/templates", json={
    "id": "alpha-tpl", "name": "Alpha memo", "project_id": "alpha",
    "inputs": [{"name": "who", "type": "string", "required": True}],
    "widget_bindings": [{"block_ref": "b1", "input_name": "who"}],
    "body": [{"ref": "b1", "type": "text", "content": "Dear {who}"}]}), "alpha creates a template", 201)
assert tpl["project_id"] == "alpha", tpl
check(client.post("/notepad/templates", json={"id": "stray-tpl", "name": "Stray", "project_id": "beta"}),
      "alpha cannot create a template in beta", 403)
check(client.post("/notepad/documents/alpha-doc/blocks/from-template",
                  json={"template_id": "alpha-tpl", "inputs": {"who": "Board"}}), "alpha instantiates its template")
assert [d["id"] for d in check(client.get("/notepad/documents"), "alpha lists documents")] == ["alpha-doc"]
assert [t["id"] for t in check(client.get("/notepad/templates"), "alpha lists templates")] == ["alpha-tpl"]

with SessionLocal() as db:
    row = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "notepad.document.created",
                                                  models_action.AuditLog.subject_id == "alpha-doc").one()
    assert row.payload.get("project_id") == "alpha", row.payload
    passed += 1

# --- beta reaches none of it ----------------------------------------------------------------
use(beta)
assert check(client.get("/notepad/documents"), "beta lists documents") == [], "beta saw alpha's document"
assert check(client.get("/notepad/templates"), "beta lists templates") == [], "beta saw alpha's template"
check(client.get("/notepad/documents/alpha-doc"), "beta cannot read alpha's document", 403)
check(client.get("/notepad/documents/alpha-doc/render"), "beta cannot render alpha's document", 403)
check(client.post("/notepad/documents/alpha-doc/render-full", json={}), "beta cannot render it in full", 403)
check(client.post("/notepad/documents/alpha-doc/export", json={"format": "pdf"}), "beta cannot export it", 403)
check(client.put("/notepad/documents/alpha-doc/blocks", json={"blocks": []}), "beta cannot wipe its blocks", 403)
check(client.post("/notepad/documents/alpha-doc/project", json={"project_id": "beta"}), "beta cannot move it", 403)
check(client.get("/notepad/templates/alpha-tpl"), "beta cannot read alpha's template", 403)
check(client.post("/notepad/templates/alpha-tpl/validate", json={"inputs": {"who": "x"}}),
      "beta cannot validate against it", 403)
check(client.post("/notepad/templates/alpha-tpl/project", json={"project_id": "beta"}), "beta cannot move the template", 403)
mine = check(client.post("/notepad/documents", json={"id": "beta-doc", "title": "Beta", "project_id": "beta"}),
             "beta creates its own document", 201)
check(client.post("/notepad/documents/beta-doc/blocks/from-template", json={"template_id": "alpha-tpl",
                                                                             "inputs": {"who": "x"}}),
      "beta cannot instantiate alpha's template into its own document", 403)
check(client.get("/notepad/documents/missing"), "a missing document is still 404", 404)

use(alpha)
blocks = check(client.get("/notepad/documents/alpha-doc"), "alpha still reads its document")["blocks"]
assert blocks[0]["content"].startswith("Confidential") and blocks[-1]["content"] == "Dear Board", blocks
check(client.get("/notepad/documents/alpha-doc/render"), "alpha renders its document")
check(client.post("/notepad/documents/alpha-doc/export", json={"format": "markdown"}), "alpha exports its document")

# --- rows from before projects stay unassigned until an admin assigns them ------------------
with SessionLocal() as db:
    now = int(time.time())
    db.add(notepad.NotepadDocument(id="legacy-doc", title="Legacy", kind="document", owner="system", blocks=[],
                                   project_id=None, created_at=now, updated_at=now))
    db.add(notepad.NptTemplate(id="legacy-tpl", name="Legacy", inputs=[], widget_bindings=[], body=[],
                               project_id=None, created_at=now, updated_at=now))
    db.commit()

for who in (alpha, beta):
    use(who)
    assert "legacy-doc" not in [d["id"] for d in check(client.get("/notepad/documents"), f"{who.id} lists")]
    assert "legacy-tpl" not in [t["id"] for t in check(client.get("/notepad/templates"), f"{who.id} lists templates")]
    check(client.get("/notepad/documents/legacy-doc"), f"{who.id} cannot read the unassigned document", 403)
    check(client.get("/notepad/templates/legacy-tpl"), f"{who.id} cannot read the unassigned template", 403)
    check(client.post("/notepad/documents/legacy-doc/project", json={"project_id": who.project_ids[0]}),
          f"{who.id} cannot claim the unassigned document", 403)

use(admin)
assert {"alpha-doc", "beta-doc", "legacy-doc"} <= {d["id"] for d in check(client.get("/notepad/documents"), "admin lists all")}
moved = check(client.post("/notepad/documents/legacy-doc/project", json={"project_id": "beta"}), "admin assigns the document")
assert moved["project_id"] == "beta", moved
moved = check(client.post("/notepad/templates/legacy-tpl/project", json={"project_id": "beta"}), "admin assigns the template")
assert moved["project_id"] == "beta", moved
plain = check(client.post("/notepad/documents", json={"title": "No project named"}), "a document with no project named", 201)
assert plain["project_id"] == "default", plain

use(beta)
check(client.get("/notepad/documents/legacy-doc"), "beta now reads the assigned document")
check(client.get("/notepad/templates/legacy-tpl"), "beta now reads the assigned template")
use(alpha)
check(client.get("/notepad/documents/legacy-doc"), "alpha still cannot", 403)

app.dependency_overrides.clear()
print(f"Notepad project scope verified: {passed} checks.")
