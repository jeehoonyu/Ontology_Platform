"""Investigations and incidents check the objects, alerts, incidents and approvals they link in batches.

Creating or changing an investigation, adding evidence to one, and opening an ops incident
checked each linked object, alert, incident and approval with its own read. Each kind is now
read in batches of 500, and the first reference, in the order given, that is missing or in
another project (or, for an object reference, of another object type) is still the one
refused. Measured as the number of statements, and checked against the rows written here.

Run from the repository root:  python oms/test_case_reference_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'case_reference_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app import models_action  # noqa: E402
from app.investigations import EvidenceItem, InvestigationWorkspace  # noqa: E402
from app.ops_control import AlertEvent, Incident  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 2_000
CEILING = 2_100
STATEMENT_CEILING = 70  # creating records an ops event, whose table checks add about 25 statements
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False




def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:300]}")
    return response.json() if response.content else {}


client.post("/tenancy/organizations", json={"id": "case-org", "display_name": "Case Org"})
client.post("/tenancy/projects", json={"id": "other", "organization_id": "case-org", "display_name": "Other"})
ok(client.post("/investigations", json={"id": "warmup", "display_name": "Warm up"}), "tables exist")
ok(client.post("/ops/incidents", json={"id": "warmup_incident", "display_name": "Warm up"}), "ops tables exist")
with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": project, "display_name": type_id, "description": None, "properties": {}, "created_at": 1, "updated_at": 1}
        for type_id, project in (("asset", "default"), ("pump", "default"), ("other_asset", "other"))])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"obj_{i:05d}", "project_id": "default", "object_type_id": "asset", "properties": {}, "created_at": 1, "updated_at": 1}
        for i in range(CORPUS)] + [
        {"id": "pump_1", "project_id": "default", "object_type_id": "pump", "properties": {}, "created_at": 1, "updated_at": 1},
        {"id": "foreign_obj", "project_id": "other", "object_type_id": "other_asset", "properties": {}, "created_at": 1, "updated_at": 1}])
    db.execute(AlertEvent.__table__.insert(), [
        {"id": alert_id, "project_id": project, "rule_id": "r", "event_id": "e", "source": "s", "severity": "high", "status": "OPEN",
         "title": alert_id, "message": None, "subject_type": None, "subject_id": None, "object_type_id": None, "object_id": None,
         "payload": {}, "created_at": 1, "updated_at": 1}
        for alert_id, project in [(f"alert_{i:05d}", "default") for i in range(CORPUS // 2)] + [("foreign_alert", "other")]])
    db.execute(Incident.__table__.insert(), [
        {"id": incident_id, "project_id": project, "display_name": incident_id, "description": None, "severity": "medium", "status": "OPEN",
         "owner": None, "linked_objects": [], "alert_ids": [], "approval_ids": [], "runbook_execution_ids": [], "timeline": [],
         "created_at": 1, "updated_at": 1}
        for incident_id, project in [(f"incident_{i:05d}", "default") for i in range(CORPUS // 2)] + [("foreign_incident", "other")]])
    db.execute(models.ActionType.__table__.insert(), [
        {"id": "approve_me", "project_id": "default", "display_name": "Approve", "description": None, "parameters": {}, "rules": {}}])
    db.execute(models_action.ApprovalRequest.__table__.insert(), [
        {"id": approval_id, "project_id": project, "action_type_id": "approve_me", "requester": "system", "parameters": {}, "status": "PENDING",
         "reason": None, "created_at": 1}
        for approval_id, project in [(f"approval_{i:05d}", "default") for i in range(CORPUS // 2)] + [("foreign_approval", "other")]])
    db.commit()

refs = [{"object_type_id": "asset", "object_id": f"obj_{i:05d}"} for i in range(CORPUS)]
alerts = [f"alert_{i:05d}" for i in range(CORPUS // 2)]
incidents = [f"incident_{i:05d}" for i in range(CORPUS // 2)]
approvals = [f"approval_{i:05d}" for i in range(CORPUS // 2)]

# ---- An investigation with every reference. ----
with StatementCount() as statements:
    made = ok(client.post("/investigations", json={"id": "case", "display_name": "Case", "object_refs": refs, "alert_ids": alerts, "incident_ids": incidents}),
              "investigation with every reference")
check(statements.count <= STATEMENT_CEILING, "statements to create an investigation", statements.count)
check(made["object_refs"] == refs and made["alert_ids"] == alerts and made["incident_ids"] == incidents, "references kept in order")

# The first reference that is not valid is the one refused, in the order given.
refusals = [
    ({"object_refs": refs[:1000] + [{"object_type_id": "other_asset", "object_id": "foreign_obj"}] + refs[1000:] + [{"object_type_id": "asset", "object_id": "missing"}]}, "'foreign_obj'"),
    ({"object_refs": refs[:5] + [{"object_type_id": "asset", "object_id": "pump_1"}, {"object_type_id": "asset", "object_id": "missing"}]}, "'pump_1'"),
    ({"object_refs": refs[:5] + [{"object_type_id": "asset"}]}, "'None'"),
    ({"alert_ids": alerts[:900] + ["missing_alert", "foreign_alert"]}, "'missing_alert'"),
    ({"alert_ids": alerts[:900] + ["foreign_alert", "missing_alert"]}, "'foreign_alert'"),
    ({"incident_ids": incidents[:900] + ["foreign_incident"] + incidents[900:]}, "'foreign_incident'"),
    ({"object_refs": [{"object_type_id": "asset", "object_id": "missing"}], "alert_ids": ["foreign_alert"]}, "'missing'"),
    ({"alert_ids": ["missing_alert"], "incident_ids": ["foreign_incident"]}, "'missing_alert'"),
]
for index, (body, named) in enumerate(refusals):
    refused = ok(client.post("/investigations", json={"id": f"refused_{index}", "display_name": "Refused", **body}), f"refusal {index}", 422)
    check(named in refused["detail"], f"refusal {index} names {named}", refused)
    patched = ok(client.patch("/investigations/case", json=body), f"patch refusal {index}", 422)
    check(named in patched["detail"], f"patch refusal {index} names {named}", patched)
with SessionLocal() as db:
    check(db.query(InvestigationWorkspace).filter(InvestigationWorkspace.id.like("refused_%")).count() == 0, "refused investigations not saved")
    check(db.get(InvestigationWorkspace, "case").object_refs == refs, "refused patch left the investigation alone")

# ---- Changing every reference at once. ----
with StatementCount() as statements:
    patched = ok(client.patch("/investigations/case", json={"object_refs": refs[::-1], "alert_ids": alerts[::-1], "incident_ids": incidents[::-1]}),
                 "change every reference")
check(statements.count <= STATEMENT_CEILING, "statements to change an investigation", statements.count)
check(patched["object_refs"] == refs[::-1] and patched["alert_ids"] == alerts[::-1], "changed references kept in order")

# ---- Evidence about every object. ----
with StatementCount() as statements:
    evidence = ok(client.post("/investigations/case/evidence", json={"id": "evidence_1", "title": "All", "object_refs": refs}), "evidence")
check(statements.count <= STATEMENT_CEILING, "statements to add evidence", statements.count)
check(evidence["object_refs"] == refs, "evidence references kept in order")
refused = ok(client.post("/investigations/case/evidence", json={"id": "evidence_2", "title": "Bad", "object_refs": refs + [{"object_type_id": "other_asset", "object_id": "foreign_obj"}]}),
             "evidence about another project's object", 422)
check("'foreign_obj'" in refused["detail"], "foreign object named", refused)
with SessionLocal() as db:
    check(db.get(EvidenceItem, "evidence_2") is None, "refused evidence not saved")

# ---- An ops incident linking every object, alert and approval. ----
linked_objects = [{"object_id": f"obj_{i:05d}"} for i in range(CORPUS // 2)] + [{"id": f"obj_{i:05d}"} for i in range(CORPUS // 2, CORPUS)]
with StatementCount() as statements:
    incident = ok(client.post("/ops/incidents", json={"id": "big_incident", "display_name": "Big", "linked_objects": linked_objects, "alert_ids": alerts, "approval_ids": approvals}),
                  "incident with every link")
check(statements.count <= STATEMENT_CEILING, "statements to open an incident", statements.count)
check(incident["linked_objects"] == linked_objects and incident["alert_ids"] == alerts and incident["approval_ids"] == approvals, "incident links kept in order")
incident_refusals = [
    ({"linked_objects": linked_objects[:10] + [{"object_id": "foreign_obj"}, {"object_id": "missing"}]}, "'foreign_obj'"),
    ({"linked_objects": linked_objects[:10] + [{"name": "no id"}]}, "'None'"),
    ({"alert_ids": alerts[:10] + ["foreign_alert"]}, "'foreign_alert'"),
    ({"approval_ids": approvals[:10] + ["missing_approval", "foreign_approval"]}, "'missing_approval'"),
    ({"approval_ids": ["foreign_approval"], "linked_objects": [{"object_id": "missing"}]}, "'missing'"),
]
for index, (body, named) in enumerate(incident_refusals):
    refused = ok(client.post("/ops/incidents", json={"id": f"refused_incident_{index}", "display_name": "Refused", **body}), f"incident refusal {index}", 422)
    check(named in refused["detail"], f"incident refusal {index} names {named}", refused)
with SessionLocal() as db:
    check(db.query(Incident).filter(Incident.id.like("refused_incident_%")).count() == 0, "refused incidents not saved")

print(f"case reference bounds: {passed} checks passed")
tmpdir.cleanup()
