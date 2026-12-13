"""Command Center shows an asset's sensitive values only to callers cleared to read them.

The asset-reliability summary, Command Center's UI state, the walkthrough, the scenario report
and the triage response returned the selected asset, the selected work order and
every risk finding with each property value, so a viewer without `view_sensitive` read what
every object route masks for them. The graph overview labelled each object node with its name
or title even where that value is masked. Each now masks for the reader. The scenario report also
listed the newest pipeline runs of every project, by id, pipeline and lineage; it now lists the
scenario's own, in project default.

Run from the repository root:  python oms/test_command_center_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'command_center_masking.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm.attributes import flag_modified  # noqa: E402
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
    check(200 <= response.status_code < 300 if expect == 200 else response.status_code == expect, label,
          f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("cc-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="cc-org", project_ids=["*"])
OPERATOR = production_auth.Principal("cc-operator", "Operator", None, ["operator"],
                                     ["view", "edit", "execute", "export"],
                                     organization_id="cc-org", project_ids=["default"])

use(ADMIN)
ok(client.post("/scenarios/asset-reliability/bootstrap", json={"actor": "test", "run_pipelines": True, "run_checks": True}),
   "the administrator bootstraps the scenario")
ok(client.post("/tenancy/organizations", json={"id": "cc-org", "display_name": "Command Org"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "other", "organization_id": "cc-org", "display_name": "other"}),
   "another project", 201)

SECRET_ASSET, SECRET_ORDER = "Secret Pump Name", "Secret order summary"
with SessionLocal() as db:
    asset = db.get(models.ObjectInstance, "asset_pump_4")
    order = db.get(models.ObjectInstance, "wo_pump_urgent")
    check(asset is not None and order is not None, "the scenario wrote its asset and work order")
    asset.properties = {**(asset.properties or {}), "name": SECRET_ASSET}
    order.properties = {**(order.properties or {}), "title": SECRET_ORDER}
    flag_modified(asset, "properties")
    flag_modified(order, "properties")
    for type_id, field in (("asset", "name"), ("work_order", "title")):
        object_type = db.get(models.ObjectType, type_id)
        properties = dict(object_type.properties or {})
        spec = properties.get(field) if isinstance(properties.get(field), dict) else {"type": "string"}
        properties[field] = {**spec, "sensitive": True}
        object_type.properties = properties
        flag_modified(object_type, "properties")
    # A run recorded in another project, newer than any of the scenario's (the foreign keys
    # borrow a scenario pipeline; what matters here is the project the run is recorded in).
    template = db.query(models.PipelineRun).first()
    db.add(models.PipelineRun(id="other-secret-run", project_id="other", pipeline_id=template.pipeline_id,
                              status="SUCCESS", input_asset_id=template.input_asset_id,
                              output_asset_id=template.output_asset_id,
                              records_in=1, records_out=1, metrics={}, lineage={},
                              created_at=4102444800, completed_at=4102444800))
    db.commit()


def secrets_in(payload):
    text = payload if isinstance(payload, str) else repr(payload)
    return [secret for secret in (SECRET_ASSET, SECRET_ORDER) if secret in text]


# --- an operator without view_sensitive -------------------------------------------------------
use(OPERATOR)
summary = ok(client.get("/scenarios/asset-reliability/summary"), "the operator reads the summary")
check(summary["selected_asset"]["properties"]["name"] == "***", "the selected asset's name reads masked",
      summary["selected_asset"]["properties"])
check(summary["selected_work_order"]["properties"]["title"] == "***", "the work order's title reads masked",
      summary["selected_work_order"]["properties"])
check(summary["risk_findings"], "the summary lists risk findings")
check(not secrets_in(summary), "the summary holds no sensitive value", secrets_in(summary))
for route in ("/ui-state/command-center", "/ui-state/walkthrough", "/scenarios/asset-reliability/workflow-state",
              "/scenarios/asset-reliability/report", "/scenarios/asset-reliability/report?format=markdown"):
    response = client.get(route)
    check(response.status_code == 200, f"{route} answers the operator", f"{response.status_code} {response.text[:300]}")
    check(not secrets_in(response.text), f"{route} holds no sensitive value", secrets_in(response.text))
report = client.get("/scenarios/asset-reliability/report").json()
check("other-secret-run" not in repr(report), "the report lists no other project's pipeline run",
      [row.get("id") for row in report.get("pipeline_runs", [])])
check(report.get("pipeline_runs"), "the report still lists the scenario's own runs")

triage = ok(client.post("/scenarios/asset-reliability/run-triage", json={"actor": "test"}), "the operator runs triage")
check(not secrets_in(triage), "the triage response holds no sensitive value", secrets_in(triage))

# --- the administrator, who holds view_sensitive ------------------------------------------------
use(ADMIN)
summary = ok(client.get("/scenarios/asset-reliability/summary"), "the administrator reads the summary")
check(summary["selected_asset"]["properties"]["name"] == SECRET_ASSET, "a cleared caller reads the name",
      summary["selected_asset"]["properties"])
app.dependency_overrides.clear()
print(f"command center masking: {passed} checks passed")
