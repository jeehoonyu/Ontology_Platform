"""Data contracts, lineage impact and backfill plans belong to a project.

The reliability router asks `execute`, a role rather than a project grant, so principals
scoped to different projects share it, and no route held a principal beyond that. Anyone
with `execute` listed every tenant's contracts, ran a contract over any asset (and read its
rows through the check results), walked the whole lineage graph, listed every backfill plan,
and read the summary across every project. Audit rows named "reliability", or whatever actor
the request body claimed.

Now a contract takes its asset's project, writing or running one needs `edit` there and
reading its runs needs `view`; a run reads only an asset in the contract's project. Lineage
impact walks only the projects the caller views. A backfill plan names one project, needs
`edit` there, and holds only that project's pipelines and assets. Lists and the summary hold
only the caller's projects, and audits name the caller. A row stored before migration 0060
with no project is reachable only by a principal who holds every project.

Run from the repository root:  python oms/test_reliability_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'reliability_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import models, models_action, production_auth, reliability_ops  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ORG = "rel-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-user", "Alpha", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["operator"], ["view", "execute"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-user", "Beta", None, ["operator"], ["view", "edit", "execute"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Reliability Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)


def asset(db, asset_id, project, records):
    db.add(models.DataAsset(id=asset_id, project_id=project, display_name=asset_id, description=None,
                            kind="dataset", asset_schema={}, records=records, created_at=1, updated_at=1))


def pipeline(db, pipeline_id, project, source, target):
    db.add(models.PipelineDefinition(id=pipeline_id, project_id=project, display_name=pipeline_id,
                                     description=None, input_asset_id=source, output_asset_id=target,
                                     mode="batch", schedule=None, steps=[], created_at=1, updated_at=1))


with SessionLocal() as db:
    reliability_ops._ensure_tables(db)
    asset(db, "alpha_rows", "alpha", [{"id": 1, "v": 3}])
    asset(db, "alpha_out", "alpha", [])
    asset(db, "beta_rows", "beta", [{"id": 9, "secret": "beta-only"}])
    asset(db, "beta_out", "beta", [{"keep": "me"}])
    pipeline(db, "alpha_pipe", "alpha", "alpha_rows", "alpha_out")
    pipeline(db, "beta_pipe", "beta", "beta_rows", "beta_out")
    # A foreign pipeline reading alpha's rows: the graph holds the edge, alpha's walk must not.
    pipeline(db, "beta_reader", "beta", "alpha_rows", "beta_out")
    db.add(reliability_ops.DataQualityContract(id="legacy_contract", display_name="Legacy", description=None,
                                               asset_id="alpha_rows", checks=[], thresholds={}, enabled=True,
                                               created_at=1, updated_at=1))
    db.add(reliability_ops.BackfillPlan(id="legacy_plan", display_name="Legacy", description=None,
                                        pipeline_ids=["alpha_pipe"], asset_ids=[], parameters={},
                                        status="DRAFT", run_results=[], created_at=1, updated_at=1))
    db.commit()

CHECKS = [{"type": "required_fields", "fields": ["id"]}]

# --- Contracts ----------------------------------------------------------------------------------
use(alpha)
mine = check(client.post("/reliability/data-contracts",
                         json={"id": "alpha_contract", "display_name": "Alpha", "asset_id": "alpha_rows", "checks": CHECKS}),
             "alpha writes a contract on its own asset")
truth(mine["project_id"] == "alpha", "the contract takes its asset's project", mine)
check(client.post("/reliability/data-contracts",
                  json={"id": "sneak", "display_name": "Sneak", "asset_id": "beta_rows", "checks": CHECKS}),
      "alpha cannot write a contract on beta's asset", 403)
use(alpha_viewer)
check(client.post("/reliability/data-contracts",
                  json={"id": "viewer_contract", "display_name": "V", "asset_id": "alpha_rows", "checks": CHECKS}),
      "a viewer cannot write a contract", 403)
use(beta)
theirs = check(client.post("/reliability/data-contracts",
                           json={"id": "beta_contract", "display_name": "Beta", "asset_id": "beta_rows", "checks": CHECKS}),
               "beta writes its own contract")
truth(theirs["project_id"] == "beta", "beta's contract is in beta", theirs)
check(client.post("/reliability/data-contracts/beta_contract/run", json={}), "beta runs its contract")

use(alpha)
listed = check(client.get("/reliability/data-contracts"), "alpha lists contracts")
truth([row["id"] for row in listed] == ["alpha_contract"], "alpha lists only its own contract",
      [row["id"] for row in listed])
run = check(client.post("/reliability/data-contracts/alpha_contract/run", json={}), "alpha runs its contract")
truth(run["project_id"] == "alpha" and run["status"] == "PASS", "the run is alpha's", run)
check(client.post("/reliability/data-contracts/alpha_contract/run", json={"asset_id": "beta_rows"}),
      "alpha cannot point its contract at beta's rows", 404)
check(client.post("/reliability/data-contracts/beta_contract/run", json={}), "alpha cannot run beta's contract", 403)
check(client.get("/reliability/data-contracts/beta_contract/runs"), "alpha cannot read beta's runs", 403)
refused = check(client.post("/reliability/data-contracts/legacy_contract/run", json={}),
                "alpha cannot run an unassigned contract", 403)
truth("not assigned" in refused.get("detail", ""), "the refusal says why", refused)
check(client.post("/reliability/data-contracts/missing/run", json={}), "a missing contract is 404", 404)

use(alpha_viewer)
check(client.post("/reliability/data-contracts/alpha_contract/run", json={}), "a viewer cannot run a contract", 403)
runs = check(client.get("/reliability/data-contracts/alpha_contract/runs"), "a viewer reads the runs")
truth(len(runs) == 1 and runs[0]["project_id"] == "alpha", "one alpha run", runs)

# --- Lineage impact -----------------------------------------------------------------------------
use(alpha)
check(client.post("/reliability/lineage-impact", json={"resource_kind": "dataset", "resource_id": "beta_rows"}),
      "beta's dataset reads as missing to alpha", 404)
impact = check(client.post("/reliability/lineage-impact", json={"resource_kind": "dataset", "resource_id": "alpha_rows"}),
               "alpha walks its own lineage")
reached = {node["id"] for node in impact["impacted_nodes"]}
truth(impact["project_id"] == "alpha", "the impact run is alpha's", impact)
truth("alpha_pipe" in reached and "alpha_out" in reached, "the walk reaches alpha's downstream", reached)
truth(not reached & {"beta_reader", "beta_out", "beta_rows"}, "the walk stops at alpha's border", reached)
use(admin)
everything = check(client.post("/reliability/lineage-impact", json={"resource_kind": "dataset", "resource_id": "alpha_rows"}),
                   "an every-project principal walks the whole graph")
truth("beta_reader" in {node["id"] for node in everything["impacted_nodes"]}, "the admin sees the foreign reader")

# --- Backfill plans -----------------------------------------------------------------------------
use(alpha)
check(client.post("/reliability/backfills", json={"id": "x1", "display_name": "x", "project_id": "alpha",
                                                  "pipeline_ids": ["beta_pipe"]}),
      "a plan cannot name another project's pipeline", 404)
check(client.post("/reliability/backfills", json={"id": "x2", "display_name": "x", "project_id": "alpha",
                                                  "pipeline_ids": ["alpha_pipe"], "asset_ids": ["beta_rows"]}),
      "a plan cannot name another project's asset", 404)
check(client.post("/reliability/backfills", json={"id": "x3", "display_name": "x", "project_id": "beta",
                                                  "pipeline_ids": []}),
      "alpha cannot file a plan in beta", 403)
plan = check(client.post("/reliability/backfills", json={"id": "alpha_plan", "display_name": "Alpha", "project_id": "alpha",
                                                         "pipeline_ids": ["alpha_pipe"], "asset_ids": ["alpha_out"]}),
             "alpha files its own plan")
truth(plan["project_id"] == "alpha", "the plan is alpha's", plan)
use(beta)
check(client.post("/reliability/backfills", json={"id": "beta_plan", "display_name": "Beta", "project_id": "beta",
                                                  "pipeline_ids": ["beta_pipe"]}), "beta files its own plan")
use(alpha_viewer)
check(client.post("/reliability/backfills/alpha_plan/run", json={}), "a viewer cannot run a plan", 403)
use(alpha)
plans = check(client.get("/reliability/backfills"), "alpha lists plans")
truth([row["id"] for row in plans] == ["alpha_plan"], "alpha lists only its own plan", [row["id"] for row in plans])
check(client.post("/reliability/backfills/beta_plan/run", json={}), "alpha cannot run beta's plan", 403)
check(client.post("/reliability/backfills/legacy_plan/run", json={}), "alpha cannot run an unassigned plan", 403)
ran = check(client.post("/reliability/backfills/alpha_plan/run", json={"actor": "someone-else"}), "alpha runs its plan")
truth(ran["status"] == "SUCCESS", "the plan ran", ran)

with SessionLocal() as db:
    actors = {row.event_type: row.actor for row in db.query(models_action.AuditLog)
              .filter(models_action.AuditLog.event_type.like("reliability.%")).all()
              if row.subject_id in {"alpha_contract", "alpha_plan"} or row.event_type == "reliability.backfill.pipeline.completed"}
    truth(actors.get("reliability.data_contract.created") == "alpha-user", "the contract audit names the caller", actors)
    truth(actors.get("reliability.backfill.ran") == "alpha-user", "the plan audit names the caller, not the body", actors)
    truth(actors.get("reliability.backfill.pipeline.completed") == "alpha-user", "the pipeline audit names the caller", actors)
    truth(db.get(models.DataAsset, "beta_out").records == [{"keep": "me"}], "beta's output is untouched")
    from app import ops_control
    events = {(row.source, row.subject_id): row.project_id for row in db.query(ops_control.OpsEvent).all()}
    truth(events.get(("data_contract", "alpha_contract")) == "alpha", "the contract's ops event is filed in alpha", events)
    truth(events.get(("data_contract", "beta_contract")) == "beta", "beta's contract event is filed in beta", events)
    truth(events.get(("backfill", "alpha_plan")) == "alpha", "the plan's ops event is filed in alpha", events)

# --- Summary ------------------------------------------------------------------------------------
summary = check(client.get("/reliability/summary"), "alpha reads the summary")
truth(summary["data_contracts"] == 1 and summary["backfills"] == 1, "alpha's counts hold only alpha", summary)
truth(all(row["project_id"] == "alpha" for row in summary["latest_contract_runs"]), "only alpha's runs listed",
      summary["latest_contract_runs"])
truth(summary["contract_runs"] == 1, "alpha counts only its own runs", summary["contract_runs"])
use(admin)
overall = check(client.get("/reliability/summary"), "the admin reads the summary")
truth(overall["data_contracts"] == 3 and overall["backfills"] == 3, "the admin counts every project", overall)
listed = check(client.get("/reliability/data-contracts"), "the admin lists contracts")
truth({row["id"] for row in listed} == {"alpha_contract", "beta_contract", "legacy_contract"}, "the admin lists all",
      [row["id"] for row in listed])
check(client.post("/reliability/data-contracts/legacy_contract/run", json={}), "the admin can still run a legacy contract")

# --- Logic functions and runbooks pass their own project ---------------------------------------
with SessionLocal() as db:
    for label, call in (
        ("a contract in another project", lambda: reliability_ops.run_data_contract_inline(
            db, contract_id="beta_contract", project_id="alpha")),
        ("lineage in another project", lambda: reliability_ops.analyze_lineage_impact_inline(
            db, resource_kind="dataset", resource_id="beta_rows", project_id="alpha")),
    ):
        try:
            call()
        except HTTPException as exc:
            truth(exc.status_code == 404, f"{label} reads as missing", exc.detail)
        else:
            truth(False, f"{label} ran")
    result = reliability_ops.run_data_contract_inline(db, contract_id="alpha_contract", project_id="alpha")
    truth(result["project_id"] == "alpha", "the logic function runs its own contract", result)
    db.rollback()

app.dependency_overrides.clear()
print(f"Reliability project scope verified: {passed} checks.")
