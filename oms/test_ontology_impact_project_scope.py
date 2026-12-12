"""Schema change impact names only what the caller can see.

`POST /ontology/changes/impact` listed every link type that references the object type,
with its id and name, whichever project owned it, and reported `reviewed reports` as the
count of every investigation report in every project. Each case below failed before the
change.

Run from the repository root:  python oms/test_ontology_impact_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'impact_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import investigations, models, production_auth  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "im-org", "display_name": "Impact Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "im-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="asset", project_id="alpha", display_name="Asset", description="",
                             properties={"name": {"type": "string"}, "risk": {"type": "number"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="beta_vendor", project_id="beta", display_name="Vendor", description="",
                             properties={"name": {"type": "string"}}, created_at=1, updated_at=1))
    db.add(models.LinkType(id="asset_parent", project_id="alpha", display_name="Asset parent", description=None,
                           source_object_type_id="asset", target_object_type_id="asset", cardinality="MANY_TO_ONE"))
    db.add(models.LinkType(id="beta_secret_supplier", project_id="beta", display_name="Beta secret supplier",
                           description=None, source_object_type_id="beta_vendor", target_object_type_id="asset",
                           cardinality="MANY_TO_MANY"))
    db.add(models.ObjectInstance(id="a1", project_id="alpha", object_type_id="asset",
                                 properties={"name": "a1", "risk": 3}, created_at=1, updated_at=1))
    for rid, p in (("r-alpha", "alpha"), ("r-beta-1", "beta"), ("r-beta-2", "beta")):
        db.add(investigations.InvestigationReport(id=rid, project_id=p, investigation_id=f"inv-{p}", title=rid,
                                                  body="", sections=[], created_at=1))
    db.commit()

REQUEST = {"object_type_id": "asset", "changes": [{"operation": "archive", "property_name": "risk"}]}

admin = ok(client.post("/ontology/changes/impact", json=REQUEST), "admin previews the impact")
check(sorted(row["id"] for row in admin["affected"]["links"]) == ["asset_parent", "beta_secret_supplier"],
      "the administrator sees both link types", admin["affected"]["links"])
check(admin["summary"]["link_types_in_other_projects"] == 0, "nothing is hidden from the administrator", admin["summary"])
check(admin["summary"]["reports_reviewed"] == 1, "reports reviewed are alpha's, the type's project", admin["summary"])

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view"],
                                    organization_id="im-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    seen = ok(client.post("/ontology/changes/impact", json=REQUEST), "alpha's analyst previews the impact")
    check([row["id"] for row in seen["affected"]["links"]] == ["asset_parent"], "only alpha's link type is named", seen["affected"]["links"])
    check("Beta secret supplier" not in str(seen), "beta's link type name does not appear", seen)
    check(seen["summary"]["link_types"] == 2 and seen["summary"]["link_types_in_other_projects"] == 1,
          "the hidden dependent still counts toward the impact", seen["summary"])
    check(seen["summary"]["reports_reviewed"] == 1, "reports in beta are not counted", seen["summary"])
    check(seen["severity"] == "HIGH" and seen["summary"]["populated_values"] == 1, "severity is unchanged", seen)

    BETA = production_auth.Principal("beta-analyst", "Beta analyst", None, ["operator"], ["view"],
                                     organization_id="im-org", project_ids=["beta"])
    app.dependency_overrides[production_auth.current_principal] = lambda: BETA
    ok(client.post("/ontology/changes/impact", json=REQUEST), "beta's analyst cannot preview alpha's type", 403)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"ontology impact project scope: {passed} checks passed")
