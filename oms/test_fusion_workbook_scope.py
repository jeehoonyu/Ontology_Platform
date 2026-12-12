"""Fusion workbooks belong to a project, and only that project's principals reach them.

`FusWorkbook` had no project: any editor listed every tenant's workbooks and read,
wrote, evaluated and wrote back from every tenant's sheets. A workbook now carries
`project_id`; its list, sheets, cells, evaluation, references and write-back are
scoped by it. A workbook made before workbooks had projects has none, and only a
principal who holds every project reaches it until one is assigned (migration 0050,
as media sets did in 0048). One request also sets or evaluates a bounded number of
cells, each of bounded length.
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'fusion_workbook_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import fusion_ops, models_action, production_auth  # noqa: E402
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
                                  organization_id="fusion-org", project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id="fusion-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id="fusion-org", project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": "fusion-org", "display_name": "Fusion Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": "fusion-org", "display_name": project}),
          f"{project} project", 201)

# --- alpha builds a workbook in its own project -----------------------------------------
use(alpha)
book = check(client.post("/fusion/workbooks", json={"id": "alpha-book", "display_name": "Alpha budget",
                                                    "project_id": "alpha"}), "alpha creates a workbook")
assert book["project_id"] == "alpha", book
check(client.post("/fusion/workbooks", json={"id": "stray-book", "display_name": "Stray", "project_id": "beta"}),
      "alpha cannot create a workbook in beta", 403)
check(client.post("/fusion/sheets", json={"id": "alpha-sheet", "workbook_id": "alpha-book", "name": "Q1"}),
      "alpha adds a sheet")
check(client.put("/fusion/sheets/alpha-sheet/cells", json={"cells": [
    {"ref": "A1", "raw": "salary"}, {"ref": "B1", "raw": "120000"}, {"ref": "B2", "raw": "=B1*2"}]}),
    "alpha writes cells")
values = check(client.post("/fusion/sheets/alpha-sheet/evaluate"), "alpha evaluates")["values"]
assert values["B2"] == 240000, values
listed = [row["id"] for row in check(client.get("/fusion/workbooks"), "alpha lists workbooks")]
assert listed == ["alpha-book"], listed

with SessionLocal() as db:
    row = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "fusion.workbook.created",
                                                  models_action.AuditLog.subject_id == "alpha-book").one()
    assert row.actor == "alpha-editor", row.actor
    assert row.payload.get("project_id") == "alpha", row.payload
    passed += 2

# --- beta reaches none of it ---------------------------------------------------------------
use(beta)
assert check(client.get("/fusion/workbooks"), "beta lists workbooks") == [], "beta saw alpha's workbook"
check(client.get("/fusion/workbooks/alpha-book/sheets"), "beta cannot list alpha's sheets", 403)
check(client.post("/fusion/sheets", json={"id": "beta-in-alpha", "workbook_id": "alpha-book", "name": "x"}),
      "beta cannot add a sheet to alpha's workbook", 403)
check(client.get("/fusion/sheets/alpha-sheet"), "beta cannot read alpha's cells", 403)
check(client.put("/fusion/sheets/alpha-sheet/cells", json={"cells": [{"ref": "B1", "raw": "0"}]}),
      "beta cannot overwrite alpha's cells", 403)
check(client.post("/fusion/sheets/alpha-sheet/evaluate"), "beta cannot evaluate alpha's sheet", 403)
check(client.get("/fusion/sheets/alpha-sheet/references"), "beta cannot list alpha's references", 403)
check(client.post("/fusion/sheets/alpha-sheet/references", json={"anchor_ref": "D1", "object_type_id": "nope",
                                                                  "property_columns": ["x"]}),
      "beta cannot materialize into alpha's sheet", 403)
check(client.post("/fusion/sheets/alpha-sheet/write-back", json={"target_object_type_id": "nope", "row_mappings": []}),
      "beta cannot write back from alpha's sheet", 403)
check(client.post("/fusion/workbooks/alpha-book/project", json={"project_id": "beta"}),
      "beta cannot move alpha's workbook", 403)
check(client.get("/fusion/sheets/missing-sheet"), "a missing sheet is still 404", 404)

use(alpha)
assert check(client.get("/fusion/sheets/alpha-sheet"), "alpha still reads its cells")["cells"][1]["raw"] == "120000"

# --- a workbook from before projects stays unassigned until an admin assigns it -------------
with SessionLocal() as db:
    now = int(time.time())
    db.add(fusion_ops.FusWorkbook(id="legacy-book", display_name="Legacy", project_id=None, created_at=now, updated_at=now))
    db.flush()
    db.add(fusion_ops.FusSheet(id="legacy-sheet", workbook_id="legacy-book", name="Old", created_at=now))
    db.commit()

for who in (alpha, beta):
    use(who)
    ids = [row["id"] for row in check(client.get("/fusion/workbooks"), f"{who.id} lists")]
    assert "legacy-book" not in ids, f"{who.id} saw the unassigned workbook"
    check(client.get("/fusion/sheets/legacy-sheet"), f"{who.id} cannot read the unassigned sheet", 403)
    check(client.post("/fusion/workbooks/legacy-book/project", json={"project_id": who.project_ids[0]}),
          f"{who.id} cannot claim the unassigned workbook", 403)

use(admin)
ids = [row["id"] for row in check(client.get("/fusion/workbooks"), "admin lists every workbook")]
assert {"alpha-book", "legacy-book"} <= set(ids), ids
moved = check(client.post("/fusion/workbooks/legacy-book/project", json={"project_id": "beta"}), "admin assigns it to beta")
assert moved["project_id"] == "beta", moved

use(beta)
check(client.get("/fusion/sheets/legacy-sheet"), "beta now reads the assigned sheet")
use(alpha)
check(client.get("/fusion/sheets/legacy-sheet"), "alpha still cannot", 403)

# --- default project, as the workspace creates it --------------------------------------------
use(admin)
plain = check(client.post("/fusion/workbooks", json={"display_name": "No project named"}), "a workbook with no project named")
assert plain["project_id"] == "default", plain

# --- bounded requests --------------------------------------------------------------------------
use(alpha)
limit = fusion_ops.MAX_CELLS_PER_REQUEST
too_many = [{"ref": f"A{i + 1}", "raw": "1"} for i in range(limit + 1)]
check(client.put("/fusion/sheets/alpha-sheet/cells", json={"cells": too_many}), "too many cells in one write", 422)
check(client.put("/fusion/sheets/alpha-sheet/cells", json={"cells": [{"ref": "C1", "raw": "x" * (fusion_ops.MAX_CELL_CHARS + 1)}]}),
      "an over-long cell", 422)
check(client.put("/fusion/sheets/alpha-sheet/cells", json={"cells": [{"ref": "C1", "raw": "x" * fusion_ops.MAX_CELL_CHARS}]}),
      "a cell at the limit")
check(client.post("/fusion/formula/evaluate", json={"cells": {f"A{i + 1}": "1" for i in range(limit + 1)}}),
      "too many cells in one stateless evaluation", 422)
check(client.post("/fusion/formula/evaluate", json={"cells": {"A1": "x" * (fusion_ops.MAX_CELL_CHARS + 1)}}),
      "an over-long stateless cell", 422)
result = check(client.post("/fusion/formula/evaluate", json={"cells": {"A1": "2", "A2": "=A1+3"}}), "a small stateless evaluation")
assert result["values"]["A2"] == 5, result

app.dependency_overrides.clear()
print(f"Fusion workbook scope verified: {passed} checks.")
