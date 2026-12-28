"""Review findings 1, 3, 5 and 6 of F1 (docs/PLAN_EVALS_ROUND_2026-12-28.md) on live webhooks.

1. A delivery's stored payload shows a reader without `view_sensitive` `***` where the action
   log does: an `action.applied` delivery's parameters written into a sensitive property, and
   a side-effect invoke's request values that a parameter filled. A cleared reader, and the
   receiver, see the real values.
3. A webhook's signing secret is `WEBHOOK_SECRET_<PROJECT>_<NAME>`: another project's name is
   refused when saved, and a stored one is refused before a send.
5. An ops event whose project was only filled in by the "default" fallback is not pushed to
   "default"'s live webhooks; one that names "default" is. Publishing an event into a project
   needs `execute` there.
6. `parameter_sets` holds at most 100 sets, and inline delivery stops at its time budget,
   leaving the rest queued for the worker.

Run from oms/:  python test_webhook_review_fixes.py
"""
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'webhook_review_fixes.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("WEBHOOK_ALLOWED_HOSTS", None)
os.environ["WEBHOOK_SECRET_ALPHA_HOOK"] = "alpha-signing-value-for-tests"
os.environ["WEBHOOK_SECRET_DEFAULT_HOOK"] = "default-signing-value-for-tests"
os.environ["WEBHOOK_SECRET_BETA_HOOK"] = "beta-signing-value-for-tests"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ops_control, platform_core, production_auth  # noqa: E402
from app import webhooks_ops as W  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expected=200):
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


RECEIVED = []
LOCK = threading.Lock()


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with LOCK:
            RECEIVED.append((self.path, body))
        if self.path == "/sleepy":
            time.sleep(1.5)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")
        except OSError:
            pass

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"


def received(path):
    with LOCK:
        return [body for p, body in RECEIVED if p == path]


ORG = "rf-org"
ADMIN = production_auth.Principal("rf-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
VIEWER = production_auth.Principal("rf-viewer", "Viewer", None, ["operator"], ["view", "edit", "execute"],
                                   organization_id=ORG, project_ids=["alpha"])
CLEARED = production_auth.Principal("rf-cleared", "Cleared", None, ["operator"],
                                    ["view", "edit", "execute", "view_sensitive"],
                                    organization_id=ORG, project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Review fixes"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
       f"project {project}", 201)

# ---------------------------------------------------------------------------
# Finding 3: the signing secret is bound to the webhook's project
# ---------------------------------------------------------------------------
for name in ("WEBHOOK_SECRET_DEFAULT_HOOK", "WEBHOOK_SECRET_BETA_HOOK", "WEBHOOK_SECRET_HOOK", "WEBHOOK_SECRET_ALPHA_"):
    refused = ok(client.post("/connections/webhooks", json={
        "id": "hook_wrong", "project_id": "alpha", "display_name": "Wrong", "mode": "side_effect",
        "live": True, "url": BASE + "/alpha", "secret_ref": name}), f"alpha may not use {name}", 422)
    truth("WEBHOOK_SECRET_ALPHA_<NAME>" in json.dumps(refused), "the refusal names the form to use", refused)
hook = ok(client.post("/connections/webhooks", json={
    "id": "hook_alpha", "project_id": "alpha", "display_name": "Alpha", "mode": "side_effect", "live": True,
    "url": BASE + "/alpha", "secret_ref": "WEBHOOK_SECRET_ALPHA_HOOK",
    "request_config": {"path": "/tickets/{ticket}", "headers": {"X-Kind": "ticket"},
                       "body_template": {"amount": "{amount}", "note": "Paid {amount} to {who}", "fixed": "static"}},
}), "alpha uses its own variable")
truth(hook["secret_configured"] is True, "its secret is configured", hook)
ok(client.patch("/connections/webhooks/hook_alpha", json={"secret_ref": "WEBHOOK_SECRET_BETA_HOOK"}),
   "a patch to another project's variable is refused", 422)

# A reference stored in another project's name (an old row, or one copied in) is refused at the send.
with SessionLocal() as db:
    db.get(W.WhWebhook, "hook_alpha").secret_ref = "WEBHOOK_SECRET_BETA_HOOK"
    db.commit()
before = len(received("/alpha"))
pinged = ok(client.post("/connections/webhooks/hook_alpha/ping"), "ping with a moved reference")
truth(pinged["status"] == "pending" and pinged["attempts"] == 1 and "made for its project" in (pinged["last_error"] or ""),
      "the attempt fails before anything is signed", pinged)
truth(len(received("/alpha")) == before, "nothing reaches the receiver", len(received("/alpha")))
truth(ok(client.get("/connections/webhooks/hook_alpha"), "read moved hook")["secret_configured"] is False,
      "secret_configured is false for another project's variable")
with SessionLocal() as db:
    db.get(W.WhWebhook, "hook_alpha").secret_ref = "WEBHOOK_SECRET_ALPHA_HOOK"
    db.commit()

# ---------------------------------------------------------------------------
# Finding 1: delivery payloads are masked for readers without view_sensitive
# ---------------------------------------------------------------------------
with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string"}, "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"name": "Ana", "salary": 100}, created_at=1, updated_at=1))
    db.add(models.ActionType(id="set_pay", project_id="alpha", display_name="Set pay", description="",
                             parameters={"person": {"type": "objectReference", "required": True},
                                         "amount": {"type": "double", "required": True},
                                         "reason": {"type": "string", "required": True}},
                             rules={"mutations": [{"op": "modify-object", "object_type_id": "person", "object_id": "$person",
                                                   "set": {"salary": "$amount"}}],
                                    "side_effects": [{"type": "webhook", "webhook_id": "hook_alpha"}]}))
    db.commit()

use(VIEWER)
SECRET_PAY = 987654
applied = ok(client.post("/ontology/action-types/set_pay/execute",
                         json={"parameters": {"person": "p1", "amount": SECRET_PAY, "reason": "promotion"}}),
             "the operator raises a salary")
truth(len(applied.get("webhook_delivery_ids") or []) == 1, "the action owes the live webhook a delivery", applied)
sent = json.loads(received("/alpha")[-1])
truth(sent["data"]["parameters"]["amount"] == SECRET_PAY, "the receiver gets the real value", sent)
log = ok(client.get("/ontology/action-log"), "the operator's action log")
truth(log[0]["parameters"]["amount"] == "***", "the action log masks it for this reader", log[0])

ok(client.post("/connections/webhooks/hook_alpha/invoke-side-effect",
               json={"parameter_sets": [{"ticket": "T-9", "amount": 4321, "who": "Bo"}]}), "a side-effect invoke")
sent_side = json.loads(received("/alpha")[-1])
truth(sent_side["data"]["request"]["body"]["amount"] == 4321, "the receiver gets the side-effect values", sent_side)


def holds(value, needles):
    text = json.dumps(value)
    return any(str(needle) in text for needle in needles)


listed = ok(client.get("/connections/webhooks/hook_alpha/deliveries"), "the uncleared reader lists deliveries")
by_source = {}
for row in listed["deliveries"]:
    by_source.setdefault(row["source"], row)
action_row, side_row = by_source["action"], by_source["side_effect_invoke"]
truth(action_row["payload"]["parameters"]["amount"] == "***", "the delivery masks the salary parameter", action_row)
truth(action_row["payload"]["parameters"]["reason"] == "promotion" and action_row["payload"]["parameters"]["person"] == "p1",
      "parameters that write no sensitive property stay", action_row)
truth(action_row["payload"]["payload"]["amount"] == "***", "the default payload (the parameters) is masked too", action_row)
request = side_row["payload"]["request"]
truth(request["body"]["amount"] == "***" and request["body"]["note"] == "***" and request["path"] == "***",
      "side-effect values a parameter filled are masked", request)
truth(request["body"]["fixed"] == "static" and request["headers"] == {"X-Kind": "ticket"} and request["method"] == "POST",
      "values the template fixed stay", request)
truth(not holds(listed, [SECRET_PAY, 4321, "Paid 4321"]), "the listing holds no masked value", listed)
one = ok(client.get(f"/connections/webhooks/hook_alpha/deliveries/{action_row['id']}"), "read one delivery")
truth(one["payload"]["parameters"]["amount"] == "***", "a single delivery is masked too", one)

use(CLEARED)
cleared = ok(client.get("/connections/webhooks/hook_alpha/deliveries"), "a cleared reader lists deliveries")
cleared_by = {row["id"]: row for row in cleared["deliveries"]}
truth(cleared_by[action_row["id"]]["payload"]["parameters"]["amount"] == SECRET_PAY
      and cleared_by[side_row["id"]]["payload"]["request"]["body"]["amount"] == 4321,
      "a cleared reader sees the real values", cleared_by)
with SessionLocal() as db:
    stored = db.get(W.WhDelivery, action_row["id"])
    truth(stored.payload["parameters"]["amount"] == SECRET_PAY, "the stored delivery keeps the real value for retries")

# The executions log of a webhook that is not live shows the same request, masked the same way.
use(ADMIN)
ok(client.post("/connections/webhooks", json={
    "id": "hook_flat", "project_id": "alpha", "display_name": "Flat", "mode": "side_effect",
    "url": BASE + "/flat",
    "request_config": {"path": "/tickets/{ticket}", "headers": {"X-Kind": "ticket"},
                       "body_template": {"amount": "{amount}", "fixed": "static"}},
}), "a webhook that is not live")
use(VIEWER)
client.post("/connections/webhooks/hook_flat/invoke-side-effect",
            json={"parameter_sets": [{"ticket": "T-7", "amount": 5555, "who": "Cy"}]})
runs = ok(client.get("/connections/webhooks/hook_flat/executions"), "the uncleared reader lists executions")
truth(len(runs) >= 1, "the invoke left an execution", runs)
truth(not holds(runs, [5555, "T-7"]) and runs[-1]["request_payload"]["body"]["fixed"] == "static",
      "the executions log masks what a parameter filled and keeps the template", runs[-1])
use(CLEARED)
truth(holds(ok(client.get("/connections/webhooks/hook_flat/executions"), "cleared executions"), [5555]),
      "a cleared reader sees the real request")

# ---------------------------------------------------------------------------
# Finding 6: parameter_sets has a maximum; inline delivery has an overall budget
# ---------------------------------------------------------------------------
use(ADMIN)
ok(client.post("/connections/webhooks/hook_alpha/invoke-side-effect",
               json={"parameter_sets": [{"ticket": str(i), "amount": i, "who": "x"} for i in range(101)]}),
   "101 parameter sets are refused", 422)
ok(client.post("/connections/webhooks", json={
    "id": "hook_sleepy", "project_id": "alpha", "display_name": "Sleepy", "mode": "side_effect", "live": True,
    "url": BASE + "/sleepy", "secret_ref": "WEBHOOK_SECRET_ALPHA_HOOK"}), "a webhook to a slow receiver")
os.environ["WEBHOOK_INLINE_TIMEOUT_SECONDS"] = "1"
os.environ["WEBHOOK_INLINE_BUDGET_SECONDS"] = "1"
started = time.monotonic()
batch = ok(client.post("/connections/webhooks/hook_sleepy/invoke-side-effect",
                       json={"parameter_sets": [{"n": i} for i in range(5)]}), "five deliveries to a slow receiver")
elapsed = time.monotonic() - started
truth(elapsed < 3.5, "inline delivery stops at its budget instead of 1 s a delivery", elapsed)
truth(batch["queued"] == 5, "every delivery is still owed", batch)
with SessionLocal() as db:
    rows = db.query(W.WhDelivery).filter(W.WhDelivery.webhook_id == "hook_sleepy").all()
    untried = [row for row in rows if row.attempts == 0 and row.status == "pending"]
    truth(len(untried) >= 3, "the deliveries past the budget stay queued, untried, for the worker",
          [(row.attempts, row.status) for row in rows])
os.environ.pop("WEBHOOK_INLINE_TIMEOUT_SECONDS")
os.environ.pop("WEBHOOK_INLINE_BUDGET_SECONDS")
hundred = ok(client.post("/connections/webhooks/hook_alpha/invoke-side-effect",
                         json={"parameter_sets": [{"ticket": "x"}] * 100}), "100 parameter sets are accepted")
truth(hundred["count"] == 100, "all hundred are taken", hundred["count"])

# ---------------------------------------------------------------------------
# Finding 5: an event that named no project is not pushed to "default"'s webhooks
# ---------------------------------------------------------------------------
ok(client.post("/connections/webhooks", json={
    "id": "hook_default", "project_id": "default", "display_name": "Default", "mode": "side_effect", "live": True,
    "url": BASE + "/default", "secret_ref": "WEBHOOK_SECRET_DEFAULT_HOOK"}), "a live webhook in default")
with SessionLocal() as db:
    platform_core._ensure_tables(db)
ok(client.post("/events/subscriptions", json={
    "id": "sub_default_scans", "project_id": "default", "display_name": "Everything",
    "filters": {"source": "security"}, "target": {"type": "webhook", "webhook_id": "hook_default"}}),
   "default subscribes its live webhook to security events", 201)


def owed_to_default():
    with SessionLocal() as db:
        return db.query(W.WhDelivery).filter(W.WhDelivery.webhook_id == "hook_default",
                                             W.WhDelivery.source == "event_subscription").count()


ok(client.post("/governance/scan", json={"records": [{"note": "nothing here"}]}), "a scan that names no project")
truth(owed_to_default() == 0, "an event filled in with the default fallback is not pushed", owed_to_default())
with SessionLocal() as db:
    ops_control.record_ops_event(db, source="security", event_type="security.note", title="no project",
                                 evaluate_alerts=False)
    db.commit()
truth(owed_to_default() == 0, "record_ops_event without a project pushes nothing", owed_to_default())
with SessionLocal() as db:
    ops_control.record_ops_event(db, source="security", event_type="security.note", title="named default",
                                 project_id="default", evaluate_alerts=False)
    db.commit()
truth(owed_to_default() == 1, "an event that names default is pushed", owed_to_default())
with SessionLocal() as db:
    ops_control.record_ops_event(db, source="security", event_type="security.note", title="payload default",
                                 payload={"project_id": "default"}, evaluate_alerts=False)
    db.commit()
truth(owed_to_default() == 2, "a project named in the payload counts as named", owed_to_default())

use(VIEWER)
ok(client.post("/events/publish", json={"source": "security", "event_type": "security.note", "title": "into default",
                                        "payload": {"project_id": "default"}}),
   "publishing into a project the caller cannot execute in is refused", 403)
truth(owed_to_default() == 2, "nothing was pushed for the refused publish", owed_to_default())
ok(client.post("/events/publish", json={"source": "security", "event_type": "security.note", "title": "own project",
                                        "payload": {"project_id": "alpha"}}), "publishing into the caller's project")

app.dependency_overrides.clear()
server.shutdown()
print(f"Webhook review fixes verified: {passed} assertions passed.")
