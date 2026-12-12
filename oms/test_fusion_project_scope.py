"""Fusion sheets read and write only ontology data in the caller's projects.

audit_tenancy_scope names `fusion_ops` as a module that never consulted
semantic_scope. A caller scoped to one project could pull another project's
objects into a sheet with an object-set reference, read another project's
dataset through LOOKUP (the endpoints and the formula), and, worst, use
write-back to change another project's objects. Each case below failed before
the change.

Run from the repository root:  python oms/test_fusion_project_scope.py
"""
import os
import tempfile
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'fusion_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, production_auth, tenancy  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "fus-org", "display_name": "Fusion Org"}), "create organization", 201)
for project_id in ("alpha", "beta", "gamma"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "fus-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p, coupon in (("alpha", 5), ("beta", 9), ("gamma", 7)):
        db.add(models.ObjectType(id=f"{p}_bond", project_id=p, display_name=f"{p} bond", description="",
                                 properties={"coupon": {"type": "number"}}, created_at=1, updated_at=1))
        db.add(models.ObjectInstance(id=f"{p}_bond_1", project_id=p, object_type_id=f"{p}_bond",
                                     properties={"coupon": coupon}, created_at=1, updated_at=1))
        db.add(models.DataAsset(id=f"{p}_rates", project_id=p, display_name=f"{p} rates",
                                records=[{"tenor": "10y", "rate": coupon / 2}], created_at=1, updated_at=1))
    # A row that names alpha's type but sits in beta: it must not be read or written through alpha.
    db.add(models.ObjectInstance(id="stray_bond", project_id="beta", object_type_id="alpha_bond",
                                 properties={"coupon": 99}, created_at=1, updated_at=1))
    # The analyst may also look at gamma, but not change it.
    db.add(tenancy.ProjectMembership(id=uuid.uuid4().hex, project_id="gamma", principal_id="alpha-analyst",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()


def coupon_of(object_id):
    with SessionLocal() as db:
        return db.get(models.ObjectInstance, object_id).properties.get("coupon")


# The local administrator (every project) can still reach everything.
wb = ok(client.post("/fusion/workbooks", json={"display_name": "Admin book"}), "admin workbook")
admin_sheet = ok(client.post("/fusion/sheets", json={"workbook_id": wb["id"], "name": "Admin"}), "admin sheet")["id"]
ok(client.put(f"/fusion/sheets/{admin_sheet}/cells", json={"cells": [
    {"ref": "A1", "raw": "=LOOKUP('beta_rates','rate','tenor','10y')"}]}), "admin cells")
check(ok(client.post(f"/fusion/sheets/{admin_sheet}/evaluate"), "admin evaluate")["values"]["A1"] == 4.5,
      "an unscoped caller still reads beta's dataset in a formula")
admin_ref = ok(client.post(f"/fusion/sheets/{admin_sheet}/references", json={
    "anchor_ref": "C1", "object_type_id": "beta_bond", "property_columns": ["coupon"]}), "admin references beta")
check(admin_ref["rows_materialized"] == 1, "an unscoped caller still materializes beta's objects", admin_ref)

ALPHA = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="fus-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    wb = ok(client.post("/fusion/workbooks", json={"display_name": "Alpha book", "project_id": "alpha"}), "alpha workbook")
    sheet = ok(client.post("/fusion/sheets", json={"workbook_id": wb["id"], "name": "S1"}), "alpha sheet")["id"]
    ok(client.put(f"/fusion/sheets/{sheet}/cells", json={"cells": [
        {"ref": "A1", "raw": "=LOOKUP('alpha_rates','rate','tenor','10y')"},
        {"ref": "A2", "raw": "=LOOKUP('beta_rates','rate','tenor','10y')"},
        {"ref": "A3", "raw": "=LOOKUP('no_such_rates','rate','tenor','10y')"},
        {"ref": "A4", "raw": "=LOOKUP('gamma_rates','rate','tenor','10y')"},
        {"ref": "B1", "raw": "42"},
    ]}), "alpha cells")

    # LOOKUP() in a formula
    values = ok(client.post(f"/fusion/sheets/{sheet}/evaluate"), "evaluate alpha's sheet")["values"]
    check(values["A1"] == 2.5, "alpha's own dataset resolves", values)
    check(values["A2"] == values["A3"], "beta's dataset reads exactly like a missing one", values)
    check(values["A2"] != 4.5, "beta's rate does not leak into the sheet", values)
    check(values["A4"] == 3.5, "a project the analyst may view (gamma) still resolves", values)

    # LOOKUP endpoints
    check(ok(client.post("/fusion/lookup", json={"dataset_id": "alpha_rates", "key_field": "tenor", "key_value": "10y",
                                                  "value_field": "rate"}), "lookup alpha")["value"] == 2.5,
          "the lookup endpoint reads alpha's dataset")
    for path, body in (
        ("/fusion/lookup", {"key_field": "tenor", "key_value": "10y", "value_field": "rate"}),
        ("/fusion/lookup-array", {"key_field": "tenor", "key_value": "10y", "value_field": "rate"}),
        ("/fusion/lookup-distinct", {"value_field": "rate"}),
        ("/fusion/lookup-dropdown", {"field": "rate"}),
        ("/fusion/lookup-sorted", {"value_field": "rate", "sort_field": "rate"}),
        ("/fusion/lookup-schema", {}),
    ):
        missing = client.post(path, json={**body, "dataset_id": "no_such_rates"})
        hidden = client.post(path, json={**body, "dataset_id": "beta_rates"})
        check(hidden.status_code == 404, f"{path} on beta's dataset is 404", hidden.text[:300])
        check(hidden.json() == {"detail": "DataAsset 'beta_rates' not found"}
              and missing.json() == {"detail": "DataAsset 'no_such_rates' not found"},
              f"{path} answers beta's dataset like a missing one", (hidden.text, missing.text))
    check(ok(client.post("/fusion/lookup", json={"table": [{"k": 1, "v": "x"}], "key_field": "k", "key_value": 1,
                                                  "value_field": "v"}), "inline table")["value"] == "x",
          "an inline table needs no project")

    # Object-set references
    ok(client.post(f"/fusion/sheets/{sheet}/references", json={
        "anchor_ref": "D1", "object_type_id": "beta_bond", "property_columns": ["coupon"]}),
       "a reference to beta's objects", 404)
    ref = ok(client.post(f"/fusion/sheets/{sheet}/references", json={
        "anchor_ref": "D1", "object_type_id": "alpha_bond", "property_columns": ["coupon"]}), "a reference to alpha's objects")
    check(ref["rows_materialized"] == 1 and [c["value"] for c in ref["written_cells"]] == ["5"],
          "only alpha's own object is materialized, not the stray row in beta", ref)

    # Write-back
    wb_body = {"target_object_type_id": "beta_bond", "row_mappings": [{"object_id": "beta_bond_1", "cells": {"coupon": "B1"}}],
               "commit": True}
    ok(client.post(f"/fusion/sheets/{sheet}/write-back", json=wb_body), "write-back into beta's type", 404)
    check(coupon_of("beta_bond_1") == 9, "beta's object is unchanged")
    ok(client.post(f"/fusion/sheets/{sheet}/write-back", json={**wb_body, "target_object_type_id": "no_such_type"}),
       "write-back into a missing type", 404)
    ok(client.post(f"/fusion/sheets/{sheet}/write-back", json={
        "target_object_type_id": "gamma_bond", "row_mappings": [{"object_id": "gamma_bond_1", "cells": {"coupon": "B1"}}],
        "commit": False}), "staging write-back into a project the analyst may only view", 403)
    ok(client.post(f"/fusion/sheets/{sheet}/write-back", json={
        "target_object_type_id": "gamma_bond", "row_mappings": [{"object_id": "gamma_bond_1", "cells": {"coupon": "B1"}}],
        "commit": True}), "committing write-back into a project the analyst may only view", 403)
    check(coupon_of("gamma_bond_1") == 7, "gamma's object is unchanged")

    result = ok(client.post(f"/fusion/sheets/{sheet}/write-back", json={
        "target_object_type_id": "alpha_bond",
        "row_mappings": [{"object_id": "alpha_bond_1", "cells": {"coupon": "B1"}},
                         {"object_id": "stray_bond", "cells": {"coupon": "B1"}}],
        "commit": True}), "write-back into alpha's type")
    staged = {e["object_id"]: e for e in result["staged_changes"]}
    check(result["objects_applied"] == 1 and staged["alpha_bond_1"]["applied"], "alpha's object is written", result)
    check(staged["stray_bond"]["found"] is False, "the stray row in beta is not found through alpha's type", result)
    check(coupon_of("alpha_bond_1") == 42 and coupon_of("stray_bond") == 99, "only alpha's object changed")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    actors = {row.event_type: row.actor for row in db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type.in_(["fusion.write_back.committed", "fusion.reference.materialized"]),
        models_action.AuditLog.actor == "alpha-analyst").all()}
check(actors.get("fusion.write_back.committed") == "alpha-analyst"
      and actors.get("fusion.reference.materialized") == "alpha-analyst",
      "the audit log names the analyst, not 'system'", actors)

print(f"FUSION PROJECT SCOPE verified: {passed} assertions passed.")
