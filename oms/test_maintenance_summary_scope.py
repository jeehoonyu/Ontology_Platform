"""The maintenance summary keeps to the caller's projects and masks sensitive values.

`GET /domains/maintenance/summary` counted the maintenance object types and listed every open
work order in every project, with each order's raw title, priority, status and asset, for any
caller who could view anything. It now passes its caller, so the counts and the list cover only
the projects the caller may view, and a work order's sensitive values read `***` for a caller
without `view_sensitive`. An order whose status is hidden stays listed, so leaving it out does not
show that it is closed. Each case below failed before the change.

Run from the repository root:  python oms/test_maintenance_summary_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'maintenance_summary_scope.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "ms-org", "display_name": "Maintenance Org"}), "create organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ms-org", "display_name": project}),
       f"create project {project}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="work_order", project_id="alpha", display_name="Work order", description="",
                             properties={"title": {"type": "string", "sensitive": True},
                                         "priority": {"type": "string"}, "status": {"type": "string"},
                                         "asset_id": {"type": "string"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="asset", project_id="alpha", display_name="Asset", description="",
                             properties={"name": {"type": "string"}}, created_at=1, updated_at=1))
    rows = [
        ("wo-a", "alpha", "work_order", {"title": "Replace seal at the vault", "priority": "high", "status": "OPEN",
                                         "asset_id": "pump-1"}),
        ("wo-closed", "alpha", "work_order", {"title": "Old job", "priority": "low", "status": "CLOSED"}),
        ("wo-b", "beta", "work_order", {"title": "Beta secret order", "priority": "critical", "status": "OPEN"}),
        ("asset-a", "alpha", "asset", {"name": "Pump 1"}),
        ("asset-b", "beta", "asset", {"name": "Beta pump"}),
        ("asset-b2", "beta", "asset", {"name": "Beta pump 2"}),
    ]
    for object_id, project, object_type, properties in rows:
        db.add(models.ObjectInstance(id=object_id, project_id=project, object_type_id=object_type,
                                     properties=properties, lineage={}, created_at=1, updated_at=1))
    db.commit()


def orders(summary):
    return {item["id"]: item for item in summary["open_work_orders"]}


admin = ok(client.get("/domains/maintenance/summary"), "the administrator reads the summary")
check(set(orders(admin)) == {"wo-a", "wo-b"}, "the administrator sees every open order", admin)
check(orders(admin)["wo-a"]["title"] == "Replace seal at the vault", "the administrator reads the title", admin)
check(admin["object_counts"]["asset"] == 3 and admin["object_counts"]["work_order"] == 3,
      "the administrator's counts cover both projects", admin)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                    organization_id="ms-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    summary = ok(client.get("/domains/maintenance/summary"), "the analyst reads the summary")
    check(set(orders(summary)) == {"wo-a"}, "the analyst sees alpha's open order only", summary)
    check("Beta secret order" not in str(summary), "beta's order never appears", summary)
    check(summary["object_counts"]["asset"] == 1 and summary["object_counts"]["work_order"] == 2,
          "the counts cover alpha only", summary)
    order = orders(summary)["wo-a"]
    check(order["title"] == "***", "the sensitive title is masked", order)
    check(order["priority"] == "high" and order["status"] == "OPEN" and order["asset_id"] == "pump-1",
          "ordinary values stay", order)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

# Hide the status too: a closed order then stays listed rather than being left out.
with SessionLocal() as db:
    work_order = db.get(models.ObjectType, "work_order")
    work_order.properties = {**work_order.properties, "status": {"type": "string", "sensitive": True}}
    db.commit()
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    summary = ok(client.get("/domains/maintenance/summary"), "the analyst reads the summary with status hidden")
    check(set(orders(summary)) == {"wo-a", "wo-closed"}, "an order with a hidden status stays listed", summary)
    check(all(item["status"] == "***" for item in summary["open_work_orders"]), "each status is masked", summary)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

CLEARED = production_auth.Principal("alpha-cleared", "Alpha cleared", None, ["operator"],
                                    ["view", "edit", "view_sensitive"], organization_id="ms-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: CLEARED
try:
    summary = ok(client.get("/domains/maintenance/summary"), "a cleared alpha caller reads the summary")
    check(set(orders(summary)) == {"wo-a"}, "a cleared caller's list leaves the closed order out", summary)
    check(orders(summary)["wo-a"]["title"] == "Replace seal at the vault", "a cleared caller reads the title", summary)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"maintenance summary scope verified: {passed} checks passed")
