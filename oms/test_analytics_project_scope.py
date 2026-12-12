"""Analytics (Contour, Quiver, Fusion) and OSDK client generation keep to the caller's projects.

audit_tenancy_scope names `analytics` and `osdk_ops` as modules that never consulted
semantic_scope: a caller scoped to one project could build an analysis over another
project's dataset or object type, list everyone's analyses, read another project's
objects through a Fusion formula, and generate a client that named every type,
link and action in the instance. Each case below failed before the change.

Run from the repository root:  python oms/test_analytics_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'analytics_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, production_auth  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "scope-org", "display_name": "Scope Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "scope-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p, coupon in (("alpha", 5), ("beta", 9)):
        db.add(models.ObjectType(id=f"{p}_bond", project_id=p, display_name=f"{p} bond", description="",
                                 properties={"coupon": {"type": "number"}, "day": {"type": "string"}},
                                 created_at=1, updated_at=1))
        db.add(models.ObjectType(id=f"{p}_issuer", project_id=p, display_name=f"{p} issuer", description="",
                                 properties={"name": {"type": "string"}}, created_at=1, updated_at=1))
        db.add(models.ObjectInstance(id=f"{p}_bond_1", project_id=p, object_type_id=f"{p}_bond",
                                     properties={"coupon": coupon, "day": "2026-01-01"}, created_at=1, updated_at=1))
        db.add(models.DataAsset(id=f"{p}_rates", project_id=p, display_name=f"{p} rates",
                                records=[{"tenor": "10y", "rate": 4.1}], created_at=1, updated_at=1))
        db.add(models.LinkType(id=f"{p}_issued_by", project_id=p, display_name="issued by",
                               source_object_type_id=f"{p}_bond", target_object_type_id=f"{p}_issuer",
                               cardinality="MANY_TO_ONE"))
        db.add(models.ActionType(id=f"{p}_reprice", project_id=p, display_name="reprice", description="",
                                 parameters={"coupon": {"type": "number"}}, rules={}))
    db.commit()

# The local administrator (every project) builds one analysis of each kind in beta.
ok(client.post("/analytics/contour", json={"id": "beta_contour", "display_name": "Beta rates", "input_asset_id": "beta_rates",
                                            "boards": []}), "admin builds a beta contour")
ok(client.post("/analytics/quiver", json={"id": "beta_quiver", "display_name": "Beta coupons", "object_type_id": "beta_bond",
                                           "time_field": "day", "value_field": "coupon"}), "admin builds a beta quiver")
ok(client.post("/analytics/fusion", json={"id": "beta_fusion", "display_name": "Beta sheet", "object_type_id": "beta_bond",
                                           "cells": {"A1": "=COUNT(beta_bond)"}}), "admin builds a beta fusion workbook")
check(ok(client.post("/analytics/fusion/beta_fusion/evaluate"), "admin evaluates beta")["results"]["A1"] == 1,
      "an unscoped caller still counts beta's objects")
ok(client.post("/analytics/quiver", json={"id": "nowhere", "display_name": "x", "object_type_id": "no_such_type",
                                           "time_field": "day", "value_field": "coupon"}), "a quiver over a missing type", 404)

ALPHA = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="scope-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    # CONTOUR
    ok(client.post("/analytics/contour", json={"id": "spy", "display_name": "x", "input_asset_id": "beta_rates", "boards": []}),
       "a contour over another project's dataset", 404)
    ok(client.post("/analytics/contour", json={"id": "alpha_contour", "display_name": "Alpha rates",
                                                "input_asset_id": "alpha_rates", "boards": []}), "a contour over alpha's dataset")
    check(ok(client.post("/analytics/contour/alpha_contour/run"), "run alpha's contour")["row_count"] == 1, "alpha's rows")
    ok(client.post("/analytics/contour/beta_contour/run"), "running beta's contour", 404)
    taken = ok(client.post("/analytics/contour", json={"id": "beta_contour", "display_name": "x",
                                                        "input_asset_id": "alpha_rates", "boards": []}),
               "reusing beta's contour id in alpha", 400)
    check("taken" in taken["detail"] and "beta" not in taken["detail"].replace("beta_contour", ""),
          "the refusal does not say whose id it is", taken)
    check([c["id"] for c in ok(client.get("/analytics/contour"), "list contours")] == ["alpha_contour"],
          "the contour list hides beta's")

    # QUIVER
    ok(client.post("/analytics/quiver", json={"id": "spy", "display_name": "x", "object_type_id": "beta_bond",
                                               "time_field": "day", "value_field": "coupon"}),
       "a quiver over another project's type", 404)
    ok(client.post("/analytics/quiver", json={"id": "alpha_quiver", "display_name": "Alpha coupons",
                                               "object_type_id": "alpha_bond", "time_field": "day", "value_field": "coupon"}),
       "a quiver over alpha's type")
    series = ok(client.post("/analytics/quiver/alpha_quiver/compute"), "compute alpha's quiver")
    check(series["stats"]["count"] == 1 and series["series"][0]["coupon"] == 5, "alpha's series", series)
    ok(client.post("/analytics/quiver/beta_quiver/compute"), "computing beta's quiver", 404)
    check([q["id"] for q in ok(client.get("/analytics/quiver"), "list quivers")] == ["alpha_quiver"],
          "the quiver list hides beta's")

    # FUSION
    ok(client.post("/analytics/fusion", json={"id": "spy", "display_name": "x", "object_type_id": "beta_bond", "cells": {}}),
       "a workbook over another project's type", 404)
    ok(client.post("/analytics/fusion", json={
        "id": "alpha_fusion", "display_name": "Alpha sheet", "object_type_id": "alpha_bond",
        "cells": {"A1": "=COUNT(alpha_bond)", "A2": "=SUM(alpha_bond.coupon)",
                  "B1": "=COUNT(beta_bond)", "B2": "=SUM(beta_bond.coupon)", "B3": "=MAX(beta_bond.coupon)",
                  "C1": "=COUNT(no_such_type)"}}), "a workbook over alpha's type")
    results = ok(client.post("/analytics/fusion/alpha_fusion/evaluate"), "evaluate alpha's workbook")["results"]
    check(results["A1"] == 1 and results["A2"] == 5, "alpha's own formulas", results)
    check(results["B1"] == 0 and results["B2"] is None and results["B3"] is None,
          "a formula naming beta's type reads like a type with no objects", results)
    check(results["B1"] == results["C1"], "another project's type is indistinguishable from a missing one", results)
    ok(client.post("/analytics/fusion/beta_fusion/evaluate"), "evaluating beta's workbook", 404)
    check([f["id"] for f in ok(client.get("/analytics/fusion"), "list workbooks")] == ["alpha_fusion"],
          "the workbook list hides beta's")

    # OSDK
    sdk = ok(client.post("/osdk/generate-client", json={}), "generate alpha's client")
    check({o["object_type_id"] for o in sdk["sdk"]} == {"alpha_bond", "alpha_issuer"}, "only alpha's object types", sdk["sdk"])
    check([a["action_type_id"] for a in sdk["actions"]] == ["alpha_reprice"], "only alpha's actions", sdk["actions"])
    bond = next(o for o in sdk["sdk"] if o["object_type_id"] == "alpha_bond")
    check([link["name"] for link in bond["links"]] == ["alpha_issued_by"], "alpha's links still appear", bond)
    check("beta" not in str(sdk), "nothing in the client names beta")
    named = ok(client.post("/osdk/generate-client", json={"object_type_ids": ["beta_bond", "alpha_bond"]}),
               "ask for beta's type by name")
    check([o["object_type_id"] for o in named["sdk"]] == ["alpha_bond"], "naming beta's type does not include it", named["sdk"])
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

# A caller who only views alpha (they edit beta, their home project, and are a viewer in
# alpha) reads and runs alpha's analyses but cannot build one there: an analysis is new work
# in the dataset's project, so it takes `edit` there.
ok(client.put("/tenancy/projects/alpha/members/alpha-viewer", json={"principal_id": "alpha-viewer", "role": "viewer"}),
   "alpha-viewer views alpha")
VIEWER = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["operator"], ["view", "edit", "execute"],
                                   organization_id="scope-org", project_ids=["beta"])
app.dependency_overrides[production_auth.current_principal] = lambda: VIEWER
try:
    ok(client.post("/analytics/contour", json={"id": "viewer_contour", "display_name": "x", "input_asset_id": "alpha_rates",
                                                "boards": []}), "a viewer cannot build a contour in alpha", 403)
    ok(client.post("/analytics/quiver", json={"id": "viewer_quiver", "display_name": "x", "object_type_id": "alpha_bond",
                                               "time_field": "day", "value_field": "coupon"}),
       "a viewer cannot build a quiver in alpha", 403)
    ok(client.post("/analytics/fusion", json={"id": "viewer_fusion", "display_name": "x", "object_type_id": "alpha_bond",
                                               "cells": {}}), "a viewer cannot build a workbook in alpha", 403)
    check(ok(client.post("/analytics/contour/alpha_contour/run"), "a viewer runs alpha's contour")["row_count"] == 1,
          "the viewer reads alpha's rows")
    listed = {c["id"] for c in ok(client.get("/analytics/contour"), "the viewer lists contours")}
    check(listed == {"alpha_contour", "beta_contour"}, "the viewer sees alpha's and their own project's contours", listed)
    ok(client.post("/analytics/contour", json={"id": "viewer_beta", "display_name": "x", "input_asset_id": "beta_rates",
                                                "boards": []}), "they still build in their own project")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    from app.analytics import ContourAnalysis  # noqa: E402
    recorded = {row.id: row.project_id for row in db.query(ContourAnalysis).all()}
check(recorded == {"beta_contour": "beta", "alpha_contour": "alpha", "viewer_beta": "beta"},
      "each contour records its dataset's project", recorded)

# A contour whose dataset left its project is not shown to that project's callers, and one
# with no project (its dataset gone before migration 0064) only to a principal who holds every project.
with SessionLocal() as db:
    db.add(ContourAnalysis(id="stale", display_name="Stale", input_asset_id="beta_rates", boards=[], project_id="alpha",
                           created_at=2, updated_at=2))
    db.commit()
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    ok(client.post("/analytics/contour/stale/run"), "a contour whose dataset is in another project", 404)
    check("stale" not in {c["id"] for c in ok(client.get("/analytics/contour"), "list")}, "the stale contour is hidden")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    actors = {row.actor for row in db.query(models_action.AuditLog)
              .filter(models_action.AuditLog.subject_id.in_(["alpha_contour", "alpha_quiver", "alpha_fusion"])).all()}
check(actors == {"alpha-analyst", "alpha-viewer"}, "the audit log records who ran the analysis, not 'system'", actors)

full = ok(client.post("/osdk/generate-client", json={}), "the administrator's client")
check({"alpha_bond", "beta_bond"} <= {o["object_type_id"] for o in full["sdk"]}, "an unscoped caller still sees every project")

print(f"Analytics and OSDK project scope verified: {passed} assertions passed.")
