"""Demo bootstraps cannot rewrite another project's resources or run without default rights.

The maintenance, Sentinel and asset-reliability bootstraps write fixed ids into the default
project, and their upserts found each row by id alone. A row of the same id in another
project was rewritten in place, and the dataset upsert also moved it into the default
project, where its records became readable. The maintenance and Sentinel bootstrap routes
also asked only for `edit` somewhere, so a caller with no rights on the default project
seeded it and ran its pipelines under a system principal.

Run from the repository root:  python oms/test_demo_bootstrap_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'demo_bootstrap.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import asset_reliability_scenario, models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def status(response, expect, label):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def as_caller(principal):
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


def add(row):
    with SessionLocal() as db:
        db.add(row)
        db.commit()


def remove(model, row_id):
    with SessionLocal() as db:
        db.delete(db.get(model, row_id))
        db.commit()


status(client.post("/tenancy/organizations", json={"id": "boot-org", "display_name": "Boot Org"}), 201, "org")
status(client.post("/tenancy/projects", json={"id": "beta-boot", "organization_id": "boot-org", "display_name": "beta"}), 201, "beta")

permissions = ["view", "edit", "execute"]
outsider = production_auth.Principal("boot-outsider", "Outsider", None, ["editor"], permissions, organization_id="boot-org", project_ids=["beta-boot"])

# A caller with rights only in beta cannot seed the default project.
as_caller(outsider)
check(client.post("/domains/maintenance/bootstrap", json={"actor": "x"}).status_code in (403, 404), "outsider cannot bootstrap maintenance")
check(client.post("/domains/sentinel/bootstrap", json={"actor": "x"}).status_code in (403, 404), "outsider cannot bootstrap sentinel")
check(client.post("/scenarios/asset-reliability/bootstrap", json={}).status_code in (403, 404), "outsider cannot bootstrap asset reliability")
as_caller(None)
with SessionLocal() as db:
    check(db.get(models.ObjectType, "facility") is None, "nothing was seeded by the outsider")

# Beta owns an object type whose id the maintenance demo uses.
add(models.ObjectType(id="asset", project_id="beta-boot", display_name="Beta asset", description="beta's own",
                      properties={"salary": {"type": "number"}}, created_at=1, updated_at=1))
body = status(client.post("/domains/maintenance/bootstrap", json={"actor": "setup"}), 409, "maintenance bootstrap refuses beta's object type")
check("asset" in str(body.get("detail")), "conflict names the id")
with SessionLocal() as db:
    row = db.get(models.ObjectType, "asset")
    check(row.project_id == "beta-boot" and row.display_name == "Beta asset", "beta's object type is unchanged")
    check(set((row.properties or {}).keys()) == {"salary"}, "beta's properties are unchanged")
remove(models.ObjectType, "asset")

# Beta owns a dataset whose id the maintenance demo uses; it must not move into default.
add(models.DataAsset(id="maintenance_raw_assets", project_id="beta-boot", display_name="Beta data", description=None,
                     kind="dataset", asset_schema={}, records=[{"ssn": "123"}], created_at=1, updated_at=1))
status(client.post("/domains/maintenance/bootstrap", json={"actor": "setup"}), 409, "maintenance bootstrap refuses beta's dataset")
with SessionLocal() as db:
    row = db.get(models.DataAsset, "maintenance_raw_assets")
    check(row.project_id == "beta-boot", "beta's dataset stays in beta")
    check(row.records == [{"ssn": "123"}], "beta's records are unchanged")
remove(models.DataAsset, "maintenance_raw_assets")

# Beta owns an action type whose id the Sentinel demo uses.
add(models.ActionType(id="publish_sentinel_report", project_id="beta-boot", display_name="Beta publish",
                      description=None, parameters={}, rules={}))
status(client.post("/domains/sentinel/bootstrap", json={"actor": "setup"}), 409, "sentinel bootstrap refuses beta's action type")
with SessionLocal() as db:
    row = db.get(models.ActionType, "publish_sentinel_report")
    check(row.project_id == "beta-boot" and row.display_name == "Beta publish", "beta's action type is unchanged")
remove(models.ActionType, "publish_sentinel_report")

# With no collisions, each bootstrap still runs, and runs again.
status(client.post("/domains/maintenance/bootstrap", json={"actor": "setup", "run_pipelines": True}), 200, "maintenance bootstrap")
status(client.post("/domains/maintenance/bootstrap", json={"actor": "setup"}), 200, "maintenance bootstrap again")
status(client.post("/domains/sentinel/bootstrap", json={"actor": "setup"}), 200, "sentinel bootstrap")
status(client.post("/domains/sentinel/bootstrap", json={"actor": "setup"}), 200, "sentinel bootstrap again")

# Beta owns the asset-reliability saved set id.
add(models.SavedObjectSet(id="asset_reliability_high_risk_assets", project_id="beta-boot", display_name="Beta set",
                          description=None, object_type_id="facility", filters={}, owner="beta", created_at=1, updated_at=1))
status(client.post("/scenarios/asset-reliability/bootstrap", json={"run_pipelines": False, "run_checks": False}), 409,
       "asset reliability bootstrap refuses beta's saved set")
with SessionLocal() as db:
    row = db.get(models.SavedObjectSet, "asset_reliability_high_risk_assets")
    check(row.project_id == "beta-boot" and row.display_name == "Beta set", "beta's saved set is unchanged")
remove(models.SavedObjectSet, "asset_reliability_high_risk_assets")

# The demo's links join only default-project rows.
with SessionLocal() as db:
    db.add(models.ObjectInstance(id="beta-facility", project_id="beta-boot", object_type_id="facility", properties={}, lineage={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="beta-asset", project_id="beta-boot", object_type_id="asset", properties={}, lineage={}, created_at=1, updated_at=1))
    db.commit()
    check(asset_reliability_scenario._ensure_link(db, "facility_has_asset", "beta-facility", "beta-asset") is None, "no link across into beta")
    check(db.get(models.LinkInstance, "facility_has_asset:beta-facility:beta-asset") is None, "no link row written")

print(f"PASS test_demo_bootstrap_project_scope ({passed} checks)")
