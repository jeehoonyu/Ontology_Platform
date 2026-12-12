"""Data lineage keeps to the caller's projects.

audit_tenancy_scope lists lineage and lineage_ops among reads that never consulted
semantic_scope. Any caller saw every project's datasets, pipelines and object
types in the lineage graph, walked upstream and downstream into other projects,
found other projects' columns, and read or changed any dataset's schema,
markings, builds and rollbacks. Each case below failed before the change.

Run from the repository root:  python oms/test_lineage_project_scope.py
"""
import os
import tempfile
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'lineage_scope.db')}"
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


def status(response, code, label):
    check(response.status_code == code, label, f"{response.status_code} {response.text[:400]}")


ok(client.post("/tenancy/organizations", json={"id": "lin-org", "display_name": "Lineage Org"}), "create organization", 201)
for project_id in ("alpha", "beta", "gamma"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "lin-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for aid, p in (("a_raw", "alpha"), ("a_clean", "alpha"), ("b_out", "beta"), ("b_secret", "beta"), ("g_ds", "gamma")):
        db.add(models.DataAsset(id=aid, project_id=p, display_name=aid, description=None, records=[],
                                created_at=1, updated_at=1))
    for pid, p, src, dst in (("ap", "alpha", "a_raw", "a_clean"), ("bp", "beta", "a_clean", "b_out"),
                             ("xp", "alpha", "a_clean", "b_secret")):
        db.add(models.PipelineDefinition(id=pid, project_id=p, display_name=pid, description=None,
                                         input_asset_id=src, output_asset_id=dst, steps=[], created_at=1, updated_at=1))
    db.add(models.PipelineRun(id="run-ap", project_id="alpha", pipeline_id="ap", status="SUCCEEDED",
                              input_asset_id="a_raw", created_at=2))
    db.add(models.PipelineRun(id="run-ap-beta", project_id="beta", pipeline_id="ap", status="FAILED",
                              input_asset_id="a_raw", created_at=3))
    for p in ("alpha", "beta"):
        db.add(models.ObjectType(id=f"{p}_case", project_id=p, display_name=f"{p} case", description="",
                                 properties={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="a1", project_id="alpha", object_type_id="alpha_case", source_asset_id="a_clean",
                                 properties={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="b1", project_id="beta", object_type_id="beta_case", source_asset_id="a_clean",
                                 properties={}, created_at=1, updated_at=1))
    db.add(tenancy.ProjectMembership(id=uuid.uuid4().hex, project_id="gamma", principal_id="alpha-analyst",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()

# The local administrator records lineage metadata in every project.
for ds, cols in (("a_clean", ["customer_id", "amount"]), ("b_out", ["customer_id", "salary"]), ("g_ds", ["customer_id"])):
    ok(client.put(f"/lineage/dataset/{ds}/schema", json={"columns": [{"name": c} for c in cols]}), f"admin registers {ds}'s schema")
for ds in ("b_out", "g_ds"):
    ok(client.post(f"/lineage/dataset/{ds}/markings", json={"marking": "PII"}), f"admin marks {ds}")
    ok(client.post(f"/lineage/dataset/{ds}/builds", json={"id": f"build-{ds}", "completed_at": 10}), f"admin builds {ds}")
ok(client.post("/lineage/dataset/a_clean/builds", json={"id": "build-a_clean", "completed_at": 5}), "admin builds a_clean")
ok(client.post("/lineage/dataset/a_raw/builds", json={"id": "build-a_raw", "completed_at": 20}), "admin builds a_raw")
ok(client.post("/lineage/dataset/b_out/rollback", json={"to_build_id": "build-b_out"}), "admin rolls back b_out")
admin_graph = ok(client.get("/lineage/graph"), "admin reads the graph")
check(admin_graph["node_count"] == 10, "an unscoped caller still sees every project", admin_graph["node_count"])

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                    organization_id="lin-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    # --- The base lineage graph ------------------------------------------
    graph = ok(client.get("/lineage/graph"), "analyst reads the graph")
    nodes = {n["id"]: n for n in graph["nodes"]}
    check(sorted(nodes) == ["a_clean", "a_raw", "alpha_case", "ap", "g_ds", "xp"],
          "the graph holds only alpha's and gamma's resources", sorted(nodes))
    check(nodes["ap"]["status"] == "SUCCEEDED", "a run recorded in beta does not set ap's status", nodes["ap"])
    edges = sorted((e["source"], e["target"], e["kind"]) for e in graph["edges"])
    check(edges == [("a_clean", "alpha_case", "hydrates"), ("a_clean", "xp", "feeds"),
                    ("a_raw", "ap", "feeds"), ("ap", "a_clean", "produces")],
          "no edge reaches into beta", edges)
    res = ok(client.get("/lineage/resource/dataset/a_clean"), "a_clean's neighbours")
    check(sorted(d["id"] for d in res["downstream"]) == ["alpha_case", "xp"], "downstream of a_clean stays in alpha", res)
    status(client.get("/lineage/resource/dataset/b_out"), 404, "beta's dataset reads as missing")

    # --- Traversal and impact ---------------------------------------------
    down = ok(client.get("/lineage/resource/dataset/a_raw/downstream"), "downstream of a_raw")
    check(sorted(n["id"] for n in down["nodes"]) == ["a_clean", "ap", "xp"], "traversal stops at beta", down["nodes"])
    up = ok(client.get("/lineage/resource/dataset/a_clean/upstream"), "upstream of a_clean")
    check(sorted(n["id"] for n in up["nodes"]) == ["a_raw", "ap"], "upstream of a_clean", up["nodes"])
    for path in ("/lineage/resource/dataset/b_out/upstream", "/lineage/resource/pipeline/bp/downstream",
                 "/lineage/impact/dataset/b_out", "/lineage/impact/marking/b_out", "/lineage/dataset/b_out/staleness"):
        status(client.get(path), 404, f"GET {path} reads as missing")
    impact = ok(client.get("/lineage/impact/dataset/a_clean"), "impact of a_clean")
    check([n["id"] for n in impact["impacted"]] == ["xp"], "impact leaves out beta's pipeline and dataset", impact)
    marking = ok(client.get("/lineage/impact/marking/g_ds"), "marking impact of gamma's dataset")
    check(marking["markings"] == ["PII"], "a visible dataset's markings still answer", marking)

    # --- Column discovery and dataset metadata ----------------------------
    found = ok(client.get("/lineage/columns/search", params={"column": "customer_id"}), "find customer_id")
    check(sorted(d["dataset_id"] for d in found["datasets"]) == ["a_clean", "g_ds"], "column search leaves out beta", found)
    check(ok(client.get("/lineage/columns/search", params={"column": "salary"}), "find salary")["count"] == 0,
          "beta's column is not found")
    status(client.get("/lineage/dataset/b_out/schema"), 404, "beta's schema reads as unregistered")
    check(ok(client.get("/lineage/dataset/b_out/markings"), "beta markings")["count"] == 0, "beta's markings read as none")
    builds = ok(client.get("/lineage/dataset/b_out/builds"), "beta builds")
    check(builds["history"] == [] and builds["metrics"]["count"] == 0, "beta's builds read as none", builds)
    check(ok(client.get("/lineage/dataset/b_out/rollbacks"), "beta rollbacks")["count"] == 0, "beta's rollbacks read as none")
    ok(client.get("/lineage/dataset/g_ds/schema"), "gamma's schema is readable")
    check(ok(client.get("/lineage/dataset/g_ds/builds"), "gamma builds")["metrics"]["count"] == 1, "gamma's builds are readable")
    stale = ok(client.get("/lineage/dataset/a_clean/staleness"), "a_clean staleness")
    check(stale["is_stale"] and [u["dataset_id"] for u in stale["newer_upstream"]] == ["a_raw"],
          "staleness compares visible upstream builds", stale)

    # --- Changes ----------------------------------------------------------
    for method, path, body in (
        ("put", "/lineage/dataset/b_out/schema", {"columns": []}),
        ("post", "/lineage/dataset/b_out/markings", {"marking": "x"}),
        ("post", "/lineage/dataset/b_out/builds", {}),
        ("post", "/lineage/dataset/b_out/rollback", {"to_build_id": "build-b_out"}),
    ):
        response = getattr(client, method)(path, json=body)
        check(response.status_code == 404 and response.json()["detail"] == "DataAsset 'b_out' not found",
              f"{method} {path} answers like a missing dataset", f"{response.status_code} {response.text[:300]}")
    for method, path, body in (
        ("put", "/lineage/dataset/g_ds/schema", {"columns": []}),
        ("post", "/lineage/dataset/g_ds/markings", {"marking": "x"}),
        ("post", "/lineage/dataset/g_ds/builds", {}),
        ("post", "/lineage/dataset/g_ds/rollback", {"to_build_id": "build-g_ds"}),
    ):
        status(getattr(client, method)(path, json=body), 403, f"{method} {path} needs edit on gamma")
    status(client.post("/lineage/dataset/a_clean/builds", json={"pipeline_id": "bp"}), 404,
           "a build naming beta's pipeline")
    ok(client.post("/lineage/dataset/a_clean/builds", json={"id": "mine", "pipeline_id": "ap", "completed_at": 30}),
       "analyst records an alpha build")
    ok(client.post("/lineage/dataset/a_clean/markings", json={"marking": "INTERNAL"}), "analyst marks a_clean")
    with SessionLocal() as db:
        actors = {row.event_type: row.actor for row in db.query(models_action.AuditLog)
                  .filter(models_action.AuditLog.subject_id == "a_clean",
                          models_action.AuditLog.actor == "alpha-analyst").all()}
    check(set(actors) == {"lineage.build.recorded", "lineage.marking.set"}, "lineage audit records the caller", actors)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"\nLineage project scope verified: {passed} assertions passed.")
