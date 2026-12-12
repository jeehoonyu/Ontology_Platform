"""Slate's live queries read only what the person running the app may see.

A Slate app belongs to no project, and its `object_set` and `object_aggregation` queries read
any object type in any project with every property unmasked. A user limited to one project
could write an app over another project's type and read its objects through
`/apps/slate/{id}/run-query`, `/resolve`, `/render` or `/event`, and Carbon, which reuses the
same resolver. Each case below failed before the change.

Run from the repository root:  python oms/test_slate_query_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'slate_scope.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "sl-org", "display_name": "Slate Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "sl-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="alpha_asset", project_id="alpha", display_name="Asset", description="",
                             properties={"name": {"type": "string"}, "risk": {"type": "number"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="beta_vendor", project_id="beta", display_name="Vendor", description="",
                             properties={"name": {"type": "string"}, "spend": {"type": "number"}},
                             created_at=1, updated_at=1))
    for i, risk in enumerate((3, 5), start=1):
        db.add(models.ObjectInstance(id=f"a{i}", project_id="alpha", object_type_id="alpha_asset",
                                     properties={"name": f"asset {i}", "risk": risk, "salary": 100000 * i},
                                     created_at=1, updated_at=1))
    # A row of beta's type recorded in alpha must not be read as beta's either way round.
    db.add(models.ObjectInstance(id="stray", project_id="alpha", object_type_id="beta_vendor",
                                 properties={"name": "stray vendor", "spend": 1}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="b1", project_id="beta", object_type_id="beta_vendor",
                                 properties={"name": "Beta secret vendor", "spend": 9000}, created_at=1, updated_at=1))
    db.commit()

QUERIES = {
    "assets": {"type": "object_set", "object_type_id": "alpha_asset"},
    "risk_total": {"type": "object_aggregation", "object_type_id": "alpha_asset", "op": "sum", "field": "risk"},
    "asset_count": {"type": "object_aggregation", "object_type_id": "alpha_asset", "op": "count"},
    "salary_total": {"type": "object_aggregation", "object_type_id": "alpha_asset", "op": "sum", "field": "salary"},
    "rich": {"type": "object_set", "object_type_id": "alpha_asset", "filters": {"salary": 200000}},
    "vendors": {"type": "object_set", "object_type_id": "beta_vendor"},
    "spend_total": {"type": "object_aggregation", "object_type_id": "beta_vendor", "op": "sum", "field": "spend"},
}
ok(client.post("/apps/slate", json={"id": "probe", "project_id": "alpha", "display_name": "Probe", "queries": QUERIES}),
   "create the Slate app")

admin = ok(client.post("/apps/slate/probe/resolve", json={"state": {}}), "admin resolves the app")["queries"]
check(admin["vendors"]["count"] == 1 and admin["vendors"]["objects"][0]["id"] == "b1",
      "the administrator reads beta's vendors from beta only", admin["vendors"])
check(admin["spend_total"] == 9000, "beta's total excludes the row recorded in alpha", admin["spend_total"])
check(admin["salary_total"] == 300000 and admin["rich"]["count"] == 1, "the administrator is cleared for salary", admin)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "execute"],
                                    organization_id="sl-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    seen = ok(client.post("/apps/slate/probe/resolve", json={"state": {}}), "alpha's analyst resolves the app")["queries"]
    check(seen["vendors"] == {"object_type_id": "beta_vendor", "count": 0, "objects": []},
          "beta's type reads as missing", seen["vendors"])
    check(seen["spend_total"] is None, "an aggregation over beta's type resolves to nothing", seen["spend_total"])
    check("Beta secret vendor" not in str(seen) and "stray vendor" not in str(seen), "no vendor row appears", seen)
    check(seen["assets"]["count"] == 2, "alpha's assets still read", seen["assets"])
    check(all(o["properties"]["salary"] == "***" for o in seen["assets"]["objects"]), "salary is masked", seen["assets"])
    check(seen["risk_total"] == 8 and seen["asset_count"] == 2, "unmasked aggregations still compute", seen)
    check(seen["salary_total"] is None, "a sum over a masked field resolves to nothing", seen["salary_total"])
    check(seen["rich"] == {"object_type_id": "alpha_asset", "count": None, "objects": [], "masked_fields": ["salary"]},
          "a set filtered on a masked field comes back empty", seen["rich"])

    one = ok(client.post("/apps/slate/probe/run-query/vendors", json={"state": {}}), "run beta's query alone")
    check(one["result"]["count"] == 0, "run-query reads beta's type as missing", one)
    rendered = ok(client.post("/apps/slate/probe/render", json={"state": {}}), "render the app")
    check("Beta secret vendor" not in str(rendered), "render shows no beta row", rendered)
    fired = ok(client.post("/apps/slate/probe/event", json={"state": {}, "events": [
        {"type": "run_query", "query": "vendors", "target": "out"}]}), "fire a run_query event")
    check(fired["state"]["out"]["count"] == 0 and "Beta secret vendor" not in str(fired), "events read beta's type as missing", fired)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"slate query project scope: {passed} checks passed")
