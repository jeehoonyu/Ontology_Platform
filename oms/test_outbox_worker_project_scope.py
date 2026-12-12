"""Outbox dispatchers claim only events in projects they may execute in.

`POST /outbox/workers/run-next` and `POST /outbox/kafka/workers/run-next` claimed the
oldest waiting event in any project and only then asked whether the caller could execute
there. A worker limited to one project took another project's event first, answered 403,
and did the same on every poll, so its own project's events never went out; naming
another project's event by id also leased it before the refusal. Each case below failed
before the change.

Run from the repository root:  python oms/test_outbox_worker_project_scope.py
"""
import os
import tempfile
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'outbox_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import event_outbox, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.event_outbox import EventOutbox, EventTransportReceipt  # noqa: E402
from app.main import app  # noqa: E402
from app.runtime import create_audit_log  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "ob-org", "display_name": "Outbox Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "ob-org", "display_name": project_id}),
       f"create project {project_id}", 201)


def queue(project_id: str, event_type: str, available_at: int) -> str:
    with SessionLocal() as db:
        create_audit_log(db, actor="outbox-scope-test", event_type=event_type, subject_type="probe",
                         subject_id=uuid.uuid4().hex, payload={"project_id": project_id})
        db.commit()
        row = db.query(EventOutbox).filter(EventOutbox.event_type == event_type).one()
        check(row.project_id == project_id, f"{event_type} is queued in {project_id}", row.project_id)
        row.available_at = available_at
        db.commit()
        return row.id


def status(model, row_id):
    with SessionLocal() as db:
        row = db.get(model, row_id)
        return (row.status, row.lease_owner) if row else None


# Beta's event is older, so an unscoped claim reaches it first.
beta_event = queue("beta", "scope.beta.first", 1)
alpha_event = queue("alpha", "scope.alpha.second", 2)

ALPHA_WORKER = production_auth.Principal("alpha-dispatcher", "Alpha dispatcher", None, ["operator"],
                                         ["view", "execute"], organization_id="ob-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA_WORKER
try:
    named = ok(client.post("/api/v1/outbox/workers/run-next", json={"worker_id": "alpha-w", "event_id": beta_event}),
               "alpha's worker names beta's event")
    check(named == {"claimed": False}, "beta's event is not claimable by alpha's worker", named)
    check(status(EventOutbox, beta_event) == ("PENDING", None), "beta's event is left unleased", status(EventOutbox, beta_event))

    first = ok(client.post("/api/v1/outbox/workers/run-next", json={"worker_id": "alpha-w"}), "alpha's worker polls")
    check(first.get("claimed") is True and first["outbox"]["id"] == alpha_event, "alpha's worker skips beta and claims alpha's event", first)
    check(first["outbox"]["status"] == "PUBLISHED", "alpha's event is published", first["outbox"])
    again = ok(client.post("/api/v1/outbox/workers/run-next", json={"worker_id": "alpha-w"}), "alpha's worker polls again")
    check(again == {"claimed": False}, "with only beta's event left, alpha's worker has nothing to claim", again)
    check(status(EventOutbox, beta_event) == ("PENDING", None), "beta's event is still waiting", status(EventOutbox, beta_event))
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

# The local administrator reaches every project and publishes beta's event.
admin = ok(client.post("/api/v1/outbox/workers/run-next", json={"worker_id": "admin-w"}), "admin polls")
check(admin.get("claimed") is True and admin["outbox"]["id"] == beta_event, "the administrator claims beta's event", admin)

# Kafka delivery: both events are published; beta's is again the older one.
os.environ["EVENT_KAFKA_BOOTSTRAP_SERVERS"] = "broker-a:9092"
os.environ["EVENT_KAFKA_SECURITY_PROTOCOL"] = "PLAINTEXT"
delivered_ids = []


def fake_publish(row, destination, settings):
    delivered_ids.append(row.id)
    return {"topic": destination, "partition": 0, "offset": len(delivered_ids) - 1, "timestamp": 1, "event_id": row.id}


event_outbox._publish_kafka = fake_publish
with SessionLocal() as db:
    db.get(EventOutbox, beta_event).published_at = 1
    db.get(EventOutbox, alpha_event).published_at = 2
    db.commit()

app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA_WORKER
try:
    named = ok(client.post("/api/v1/outbox/kafka/workers/run-next", json={"worker_id": "alpha-k", "event_id": beta_event}),
               "alpha's Kafka worker names beta's event")
    check(named == {"claimed": False} and delivered_ids == [], "beta's event is not sent by alpha's Kafka worker", named)
    with SessionLocal() as db:
        receipts = db.query(EventTransportReceipt).filter(EventTransportReceipt.outbox_event_id == beta_event).count()
    check(receipts == 0, "no receipt is opened for beta's event", receipts)

    sent = ok(client.post("/api/v1/outbox/kafka/workers/run-next", json={"worker_id": "alpha-k"}), "alpha's Kafka worker polls")
    check(sent.get("claimed") is True and sent["outbox"]["id"] == alpha_event and delivered_ids == [alpha_event],
          "alpha's Kafka worker delivers alpha's event, not the older beta one", sent)
    more = ok(client.post("/api/v1/outbox/kafka/workers/run-next", json={"worker_id": "alpha-k"}), "alpha's Kafka worker polls again")
    check(more == {"claimed": False} and delivered_ids == [alpha_event], "beta's event is left for a worker that may send it", more)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

admin_sent = ok(client.post("/api/v1/outbox/kafka/workers/run-next", json={"worker_id": "admin-k"}), "admin's Kafka worker polls")
check(admin_sent.get("claimed") is True and delivered_ids == [alpha_event, beta_event], "the administrator delivers beta's event", admin_sent)

print(f"outbox worker project scope: {passed} checks passed")
