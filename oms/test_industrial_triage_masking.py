"""Industrial triage and its report show an asset's sensitive values only to those cleared.

Triage returned the chosen asset with every property value, and the report listed each
asset's name and maintenance state, to callers without `view_sensitive`. It also wrote the
asset's name into the incident title, the ops event and the recommendation, rows any viewer
of the project reads. Now the response and the report mask sensitive values for the caller,
and the written titles use the asset id where its name is sensitive.

Run from the repository root:  python oms/test_industrial_triage_masking.py
"""
import os
import tempfile

temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(temporary.name, 'industrial-masking.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm.attributes import flag_modified  # noqa: E402
from app import industrial_workflow, investigations, models, ops_control, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("im-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="im-org", project_ids=["plant"])
ENGINEER = production_auth.Principal("im-engineer", "Engineer", None, ["operator"],
                                     ["view", "edit", "execute", "export"],
                                     organization_id="im-org", project_ids=["plant"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": "im-org", "display_name": "Industrial Org"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "plant", "organization_id": "im-org", "display_name": "plant"}),
   "project", 201)
records = [
    {"asset_key": "pump-4", "asset_name": "Secret Pump Alpha", "condition": "DEGRADED", "priority": "high",
     "failure_probability": 0.91, "lat": 37.79, "lon": -122.40, "serial": "P-004"},
    {"asset_key": "chiller-2", "asset_name": "Hidden Chiller Beta", "condition": "RUNNING", "priority": "medium",
     "failure_probability": 0.22, "lat": 37.78, "lon": -122.41, "serial": "C-002"},
]
ok(client.post("/data-assets", json={
    "id": "plant-assets", "project_id": "plant", "display_name": "Plant assets", "kind": "dataset",
    "asset_schema": {"asset_key": "string", "asset_name": "string", "condition": "string", "priority": "string",
                     "failure_probability": "number", "lat": "number", "lon": "number", "serial": "string"},
    "records": records,
}), "dataset")
onboarded = ok(client.post("/api/v1/industrial/workflows/asset-reliability/onboard", json={
    "project_id": "plant", "source_asset_id": "plant-assets", "display_name": "Plant Asset",
    "mapping": {"id_field": "asset_key", "name_field": "asset_name", "status_field": "condition",
                "criticality_field": "priority", "risk_field": "failure_probability",
                "latitude_field": "lat", "longitude_field": "lon",
                "serial_number_field": "serial"},
    "risk_threshold": 0.7,
}), "onboard")
check(onboarded["status"] == "READY", "onboarding is ready", onboarded.get("status"))

type_id = industrial_workflow._ids("plant")["object_type"]
with SessionLocal() as db:
    object_type = db.get(models.ObjectType, type_id)
    properties = dict(object_type.properties or {})
    for field in ("name", "maintenance_state"):
        check(field in properties, f"the asset type has a {field} property", sorted(properties))
        properties[field] = {**(properties[field] if isinstance(properties[field], dict) else {"type": "string"}),
                             "sensitive": True}
    object_type.properties = properties
    flag_modified(object_type, "properties")
    db.commit()

SECRETS = ("Secret Pump Alpha", "Hidden Chiller Beta")


def secrets_in(payload):
    return [secret for secret in SECRETS if secret in repr(payload)]


# --- an engineer without view_sensitive -------------------------------------------------------
use(ENGINEER)
triage = ok(client.post("/api/v1/industrial/workflows/asset-reliability/triage", json={"project_id": "plant"}),
            "the engineer runs triage")
check(triage["object"]["properties"].get("name") == "***", "the asset's name reads masked", triage["object"])
check(not secrets_in(triage), "the triage response holds no sensitive name", secrets_in(triage))

with SessionLocal() as db:
    incident = db.get(ops_control.Incident, industrial_workflow._ids("plant")["incident"])
    events = db.query(ops_control.OpsEvent).filter(ops_control.OpsEvent.project_id == "plant").all()
    reports = db.query(investigations.InvestigationReport).filter(
        investigations.InvestigationReport.project_id == "plant").all()
    check(incident is not None and not secrets_in(incident.display_name), "the incident title holds no name",
          incident.display_name if incident else None)
    check(not secrets_in([event.title for event in events]), "no ops event title holds a name",
          [event.title for event in events])
    check(reports and not secrets_in([(report.body, report.sections) for report in reports]),
          "the stored report holds no name", secrets_in([(r.body, r.sections) for r in reports]))

report = ok(client.get("/api/v1/industrial/workflows/asset-reliability/report?project_id=plant"),
            "the engineer exports the report")
check(report["findings"] and all(item["name"] == "***" and item["maintenance_state"] == "***"
                                 for item in report["findings"]), "report findings read masked", report["findings"])
check(not secrets_in(report), "the report holds no sensitive name", secrets_in(report))
markdown = client.get("/api/v1/industrial/workflows/asset-reliability/report?project_id=plant&format=markdown")
check(markdown.status_code == 200 and not secrets_in(markdown.text), "the markdown report holds no name",
      secrets_in(markdown.text))

# --- an administrator, who holds view_sensitive -----------------------------------------------
use(ADMIN)
report = ok(client.get("/api/v1/industrial/workflows/asset-reliability/report?project_id=plant"),
            "the administrator exports the report")
check("Secret Pump Alpha" in {item["name"] for item in report["findings"]}, "a cleared caller reads names",
      report["findings"])

app.dependency_overrides.clear()
print(f"industrial triage masking: {passed} checks passed")
