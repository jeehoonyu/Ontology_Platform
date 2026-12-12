"""Fusion sheets respect sensitive-property masking.

`POST /fusion/sheets/{id}/references` copied every listed property into the sheet's stored
cells, sensitive ones included, and filtered on any property; the write-back preview
reported each property's current value. A sheet belongs to no project, so a caller without
`view_sensitive` could read a sensitive value this way and leave it in cells others read.
Each case below failed before the change.

Run from the repository root:  python oms/test_fusion_sheet_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'fusion_masking.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "fm-org", "display_name": "Fusion Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "fm-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="employee", project_id="alpha", display_name="Employee", description="",
                             properties={"name": {"type": "string"}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for i, (name, team, salary) in enumerate([("Ana", "red", 123456), ("Bo", "blue", 98765)], start=1):
        db.add(models.ObjectInstance(id=f"e{i}", project_id="alpha", object_type_id="employee",
                                     properties={"name": name, "team": team, "salary": salary}, created_at=1, updated_at=1))
    db.commit()

workbook = ok(client.post("/fusion/workbooks", json={"display_name": "Payroll", "project_id": "alpha"}), "create a workbook")
sheet = ok(client.post("/fusion/sheets", json={"workbook_id": workbook["id"], "name": "Payroll"}), "create a sheet")["id"]
REFERENCE = {"anchor_ref": "A1", "object_type_id": "employee", "property_columns": ["name", "salary"]}

admin = ok(client.post(f"/fusion/sheets/{sheet}/references", json=REFERENCE), "admin materializes employees")
check({c["ref"]: c["value"] for c in admin["written_cells"]}["B1"] == "123456", "the administrator reads salary", admin)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="fm-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    seen = ok(client.post(f"/fusion/sheets/{sheet}/references", json={**REFERENCE, "anchor_ref": "D1"}),
              "alpha's analyst materializes employees")
    cells = {c["ref"]: c["value"] for c in seen["written_cells"]}
    check(cells == {"D1": "Ana", "E1": "***", "D2": "Bo", "E2": "***"}, "salary is written masked", cells)
    stored = ok(client.post(f"/fusion/sheets/{sheet}/evaluate"), "evaluate the sheet")["values"]
    check(stored.get("E1") == "***" and "123456" not in str({k: v for k, v in stored.items() if k.startswith("E")}),
          "the stored cells hold the mask, not the salary", stored)
    check(ok(client.post(f"/fusion/sheets/{sheet}/references", json={
        "anchor_ref": "G1", "object_type_id": "employee", "property_columns": ["name"], "filters": {"team": "red"}}),
        "filter on an unmasked field")["rows_materialized"] == 1, "an unmasked filter still works")
    refused = client.post(f"/fusion/sheets/{sheet}/references", json={
        "anchor_ref": "H1", "object_type_id": "employee", "property_columns": ["name"], "filters": {"salary": 123456}})
    check(refused.status_code == 403 and refused.json()["detail"]["fields"] == ["salary"], "a masked filter is refused", refused.text)

    ok(client.put(f"/fusion/sheets/{sheet}/cells", json={"cells": [{"ref": "Z1", "raw": "1"}]}), "write a cell")
    preview = ok(client.post(f"/fusion/sheets/{sheet}/write-back", json={
        "target_object_type_id": "employee", "commit": False,
        "row_mappings": [{"object_id": "e1", "cells": {"salary": "Z1", "team": "Z1"}}]}), "preview a write-back")
    changes = preview["staged_changes"][0]["changes"]
    check(changes["salary"]["old"] == "***" and changes["team"]["old"] == "red", "the preview masks the old salary", changes)
    check("123456" not in str(preview), "the salary does not appear in the preview", preview)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    check(db.get(models.ObjectInstance, "e1").properties["salary"] == 123456, "the preview changed nothing")

print(f"fusion sheet masking: {passed} checks passed")
