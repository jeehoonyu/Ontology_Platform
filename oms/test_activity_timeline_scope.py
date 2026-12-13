"""Platform events and the activity timeline keep to the caller's projects and mask.

`GET /events`, `GET /events/summary`, `GET /activity/timeline` and
`GET /activity/objects/{type}/{id}/timeline` took no principal at all. They returned every
project's ops events, every audit row (an action's parameters travel in its payload) and an
object's history snapshots with their raw property values, so a caller with rights in one
project read another's events and sensitive values.

Run from the repository root:  python oms/test_activity_timeline_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'activity_timeline.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import decision_intelligence, models, models_action, ops_control, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def as_caller(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ok(client.post("/tenancy/organizations", json={"id": "act-org", "display_name": "Act Org"}), "org", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha-act", "organization_id": "act-org", "display_name": "alpha"}), "alpha", 201)
ok(client.post("/tenancy/projects", json={"id": "beta-act", "organization_id": "act-org", "display_name": "beta"}), "beta", 201)

with SessionLocal() as db:
    ops_control._ensure_tables(db)
    decision_intelligence.ObjectSnapshot.__table__.create(bind=db.get_bind(), checkfirst=True)
    for project in ("alpha-act", "beta-act"):
        type_id = f"{project}-person"
        db.add(models.ObjectType(id=type_id, project_id=project, display_name="Person", description=None,
                                 properties={"name": {"type": "string"}, "salary": {"type": "number", "sensitive": True}},
                                 created_at=1, updated_at=1))
        db.flush()
        db.add(models.ObjectInstance(id=f"{project}-p1", project_id=project, object_type_id=type_id,
                                     properties={"name": "P", "salary": 99000}, lineage={}, created_at=1, updated_at=1))
        db.add(ops_control.OpsEvent(id=f"{project}-event", project_id=project, source="test", event_type="test.event",
                                    severity="high", status="OPEN", title=f"{project} event", message=None,
                                    subject_type="object", subject_id=f"{project}-p1", object_type_id=type_id,
                                    object_id=f"{project}-p1", payload={}, created_at=10))
        db.add(models_action.AuditLog(id=f"{project}-audit", actor="someone", event_type="action.executed",
                                      subject_type="object", subject_id=f"{project}-p1",
                                      payload={"project_id": project, "parameters": {"salary": 99000}}, created_at=11))
        db.add(decision_intelligence.ObjectSnapshot(id=f"{project}-snap", project_id=project, object_id=f"{project}-p1",
                                                    object_type_id=type_id, properties={"name": "P", "salary": 99000},
                                                    lineage={}, event_type="object.updated", actor="someone", seq=1,
                                                    created_at=12))
    db.commit()

with SessionLocal() as db:
    from app import property_masking
    sensitive = property_masking.uncleared(db, project_ids=["alpha-act"], object_type_ids=["alpha-act-person"])
    masks_salary = sensitive.is_masked("alpha-act-person", "salary")

permissions = ["view", "edit", "execute"]
alpha_viewer = production_auth.Principal("act-alpha", "Alpha", None, ["viewer"], ["view"], organization_id="act-org", project_ids=["alpha-act"])

as_caller(alpha_viewer)
events = ok(client.get("/events"), "alpha lists events")["events"]
ids = {event["id"] for event in events}
check("alpha-act-event" in ids, "alpha sees its own event")
check("beta-act-event" not in ids, "alpha does not see beta's event")
summary = ok(client.get("/events/summary"), "alpha event summary")
check(summary["total"] == 1, f"summary counts only alpha's events: {summary['total']}")
check(all(item["id"] != "beta-act-event" for item in summary["latest"]), "summary latest has no beta event")

timeline = ok(client.get("/activity/timeline"), "alpha activity timeline")["timeline"]
kinds_ids = {(row["kind"], row["id"]) for row in timeline}
check(("audit_log", "alpha-act-audit") in kinds_ids, "alpha's audit row is on the timeline")
check(("audit_log", "beta-act-audit") not in kinds_ids, "beta's audit row is not")
check(("ops_event", "beta-act-event") not in kinds_ids, "beta's event is not")

ok(client.get("/activity/objects/beta-act-person/beta-act-p1/timeline"), "beta object timeline is missing to alpha", 404)
own = ok(client.get("/activity/objects/alpha-act-person/alpha-act-p1/timeline"), "alpha object timeline")["timeline"]
snaps = [row for row in own if row["kind"] == "object_snapshot"]
check(len(snaps) == 1, "alpha sees its object's snapshot")
check(masks_salary, "the fixture's salary property is sensitive")
check(snaps[0]["payload"]["properties"]["salary"] != 99000, "a sensitive snapshot value is masked for a viewer")
check(snaps[0]["payload"]["properties"]["name"] == "P", "a plain snapshot value is shown")

# A caller who reads every project still sees both.
as_caller(production_auth._local_principal())
ids = {event["id"] for event in ok(client.get("/events"), "local lists events")["events"]}
check({"alpha-act-event", "beta-act-event"} <= ids, "an all-projects caller sees both events")
beta = ok(client.get("/activity/objects/beta-act-person/beta-act-p1/timeline"), "local reads beta's object timeline")["timeline"]
check(any(row["kind"] == "object_snapshot" for row in beta), "an all-projects caller sees beta's snapshot")

print(f"PASS test_activity_timeline_scope ({passed} checks)")
