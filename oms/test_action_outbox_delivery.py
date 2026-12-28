"""The action outbox status moves with what the action owes (G4 of PLAN_EVALS_ROUND_2026-12-28, R8).

`POST /actions/execute` returns `outbox_event_id`, and its row stayed PENDING forever. Now the row
lists the live webhook deliveries the action owes (a webhook side effect naming a live webhook,
or the `action.executed` event pushed to a subscribed live webhook) and its status follows them:
PENDING, DELIVERED when every one has landed (or at once when there are none), DEAD_LETTER when
one gives up. `GET /actions/outbox/{id}` reads it, project-scoped.

A local receiver on 127.0.0.1 stands for the other side; the clock is passed to `deliver_due`.

Run from oms/:  python test_action_outbox_delivery.py
"""
import hashlib
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'action_outbox.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("WEBHOOK_ALLOWED_HOSTS", None)
os.environ["WEBHOOK_MAX_ATTEMPTS"] = "2"
os.environ.pop("WEBHOOK_RETRY_BASE_SECONDS", None)
os.environ["WEBHOOK_SECRET_DEFAULT_OUTBOX"] = "outbox-signing-" + hashlib.sha256(os.urandom(16)).hexdigest()[:16]

from fastapi.testclient import TestClient  # noqa: E402

from app import models_action, platform_core, production_auth  # noqa: E402
from app import webhooks_ops as W  # noqa: E402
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


ANSWERS = {"/ok": 200, "/down": 500}
RECEIVED = []
LOCK = threading.Lock()


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with LOCK:
            RECEIVED.append((self.path, body))
            status = ANSWERS.get(self.path, 404)
        data = b"{}"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"


def received(path):
    with LOCK:
        return [body for p, body in RECEIVED if p == path]


ORG = "outbox-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Outbox Org"}), "organization", 201)
check(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": ORG, "display_name": "alpha"}),
      "project alpha", 201)
for hook_id, path in (("hook_ok", "/ok"), ("hook_down", "/down")):
    check(client.post("/connections/webhooks", json={
        "id": hook_id, "display_name": hook_id, "mode": "side_effect", "live": True,
        "url": BASE + path, "secret_ref": "WEBHOOK_SECRET_DEFAULT_OUTBOX",
    }), f"live webhook {hook_id}")


def outbox(outbox_id, expected=200, **params):
    return check(client.get(f"/actions/outbox/{outbox_id}", params=params), f"read outbox {outbox_id}", expected)


def action(action_id, side_effects):
    check(client.post("/action-types", json={
        "id": action_id, "display_name": action_id, "description": "",
        "parameters": {"symbol": {"type": "string", "required": True}},
        "rules": {"side_effects": side_effects},
    }), f"create action {action_id}")


# ---------------------------------------------------------------------------
# 1. A live webhook side effect whose delivery lands: DELIVERED
# ---------------------------------------------------------------------------
action("notify_ok", [{"type": "webhook", "url": "http://legacy", "webhook_id": "hook_ok", "payload": {"k": 1}}])
applied = check(client.post("/ontology/action-types/notify_ok/execute", json={"parameters": {"symbol": "SPY"}}),
                "execute notify_ok")
truth(len(applied["outbox_event_ids"]) == 1 and len(applied["webhook_delivery_ids"]) == 1,
      "the action names its outbox row and its delivery", applied)
ok_id = applied["outbox_event_ids"][0]
sent = json.loads(received("/ok")[-1])
truth(sent["data"]["outbox_event_id"] == ok_id, "the receiver can correlate the delivery with the handle", sent)
handle = outbox(ok_id)
truth(handle["status"] == "DELIVERED", "delivered inline, the row is DELIVERED", handle)
delivery = handle["delivery"]
truth(delivery["in_app_consumers"] == 1 and delivery["delivered"] == 1 and delivery["pending"] == 0
      and delivery["consumers"][0]["id"] == applied["webhook_delivery_ids"][0]
      and delivery["consumers"][0]["status"] == "delivered" and delivery["delivered_at"] and delivery["error"] is None,
      "the consumer, its status and when", delivery)
truth(handle["action_log_id"] == applied["action_log_id"] and "parameters" not in handle,
      "the handle names the action log entry, not the parameters", handle)

# ---------------------------------------------------------------------------
# 2. A receiver that keeps failing: PENDING while retried, DEAD_LETTER when it gives up,
#    and redelivery brings it back
# ---------------------------------------------------------------------------
action("notify_down", [{"type": "webhook", "url": "http://legacy", "webhook_id": "hook_down"}])
applied = check(client.post("/ontology/action-types/notify_down/execute", json={"parameters": {"symbol": "QQQ"}}),
                "execute notify_down")
down_id = applied["outbox_event_ids"][0]
down_delivery = applied["webhook_delivery_ids"][0]
handle = outbox(down_id)
truth(handle["status"] == "PENDING" and handle["delivery"]["pending"] == 1
      and handle["delivery"]["consumers"][0]["attempts"] == 1
      and handle["delivery"]["consumers"][0]["last_error"] == "HTTP 500" and handle["delivery"]["error"] is None,
      "after one failed attempt the row waits, showing the attempt; it has not given up", handle)
with SessionLocal() as db:
    row = db.get(W.WhDelivery, down_delivery)
    later = row.next_attempt_at
    last = W.deliver_due(db, now=later, ids=[down_delivery])
truth(last[0]["status"] == "dead_letter", "the last attempt dead-letters the delivery", last)
handle = outbox(down_id)
truth(handle["status"] == "DEAD_LETTER" and handle["delivery"]["error"] == "HTTP 500"
      and handle["delivery"]["failed_delivery_id"] == down_delivery and handle["delivery"]["failed_at"]
      and handle["delivery"]["dead_letter"] == 1,
      "the row says it gave up, with the error", handle)
ANSWERS["/down"] = 200
again = check(client.post(f"/connections/webhooks/hook_down/deliveries/{down_delivery}/redeliver"), "redeliver")
truth(again["status"] == "delivered", "redelivered once the receiver is back", again)
handle = outbox(down_id)
truth(handle["status"] == "DELIVERED" and handle["delivery"]["error"] is None,
      "the dead-lettered action is DELIVERED after redelivery", handle)

# Put back to pending without an inline attempt: the row follows it to PENDING.
ANSWERS["/down"] = 500
applied = check(client.post("/ontology/action-types/notify_down/execute", json={"parameters": {"symbol": "IWM"}}),
                "execute notify_down again")
second_id, second_delivery = applied["outbox_event_ids"][0], applied["webhook_delivery_ids"][0]
with SessionLocal() as db:
    W.deliver_due(db, now=db.get(W.WhDelivery, second_delivery).next_attempt_at, ids=[second_delivery])
truth(outbox(second_id)["status"] == "DEAD_LETTER", "dead-lettered again")
os.environ["WEBHOOK_INLINE_DELIVERY"] = "false"
try:
    check(client.post(f"/connections/webhooks/hook_down/deliveries/{second_delivery}/redeliver"), "redeliver, queued")
finally:
    os.environ.pop("WEBHOOK_INLINE_DELIVERY", None)
handle = outbox(second_id)
truth(handle["status"] == "PENDING" and handle["delivery"]["error"] is None,
      "a redelivery that is only queued makes the row PENDING again", handle)

# ---------------------------------------------------------------------------
# 3. Nothing owed in the app: DELIVERED at once, and the block says why
# ---------------------------------------------------------------------------
action("notify_legacy", [{"type": "webhook", "url": "http://legacy"}])
applied = check(client.post("/ontology/action-types/notify_legacy/execute", json={"parameters": {"symbol": "GLD"}}),
                "execute a url-only side effect")
handle = outbox(applied["outbox_event_ids"][0])
truth(handle["status"] == "DELIVERED" and handle["delivery"]["in_app_consumers"] == 0
      and "not tracked" in handle["delivery"]["note"] and "webhook_delivery_ids" not in applied,
      "a url-only side effect owes nothing in the app", handle)

action("plain_action", [])
executed = check(client.post("/actions/execute", json={
    "action_type_id": "plain_action", "parameters": {"symbol": "TLT"}, "idempotency_key": "plain-1"}),
    "execute through /actions/execute")
truth(executed["status"] == "SUCCESS" and executed["outbox_status"] == "DELIVERED",
      "with no subscribed live webhook the handle is DELIVERED", executed)
handle = outbox(executed["outbox_event_id"])
truth(handle["status"] == "DELIVERED" and handle["delivery"]["consumers"] == []
      and handle["mutated_object_ids"] == executed["mutated_object_ids"], "and reads so", handle)

# ---------------------------------------------------------------------------
# 4. /actions/execute with a subscription pushing action.executed to a live webhook
# ---------------------------------------------------------------------------
with SessionLocal() as db:
    platform_core._ensure_tables(db)
check(client.post("/events/subscriptions", json={
    "id": "sub_actions", "project_id": "default", "display_name": "Executed actions",
    "filters": {"event_type": "action.executed"}, "target": {"type": "webhook", "webhook_id": "hook_ok"},
}), "subscribe a live webhook to executed actions", 201)
before = len(received("/ok"))
executed = check(client.post("/actions/execute", json={
    "action_type_id": "plain_action", "parameters": {"symbol": "TLT"}, "idempotency_key": "plain-2"}),
    "execute with a subscriber")
truth(executed["outbox_status"] == "PENDING", "the pushed event is owed", executed)
handle = outbox(executed["outbox_event_id"])
pushed_id = handle["delivery"]["consumers"][0]["id"]
truth(handle["status"] == "PENDING" and handle["delivery"]["in_app_consumers"] == 1
      and handle["delivery"]["consumers"][0]["source"] == "event_subscription", "the consumer is listed", handle)
with SessionLocal() as db:
    done = W.deliver_due(db, ids=[pushed_id])
truth(done[0]["status"] == "delivered" and len(received("/ok")) == before + 1, "the worker delivers it", done)
handle = outbox(executed["outbox_event_id"])
truth(handle["status"] == "DELIVERED" and handle["delivery"]["delivered"] == 1, "and the handle follows", handle)
cached = check(client.post("/actions/execute", json={
    "action_type_id": "plain_action", "parameters": {"symbol": "TLT"}, "idempotency_key": "plain-2"}), "retry")
truth(cached["status"] == "SUCCESS_CACHED" and cached["outbox_event_id"] == executed["outbox_event_id"],
      "a retry returns the same handle", cached)

# A delivery that names an outbox row which does not list it moves nothing.
with SessionLocal() as db:
    hook_row = db.get(W.WhWebhook, "hook_down")
    stray = W.enqueue_delivery(db, hook_row, "action.applied", {"outbox_event_id": ok_id}, source="action", now=5)
    db.commit()
    stray_id = stray.id
    for step in range(2):
        W.deliver_due(db, now=5 + 10**6 * (step + 1), ids=[stray_id])
    truth(db.get(W.WhDelivery, stray_id).status == "dead_letter", "the stray delivery dead-letters")
truth(outbox(ok_id)["status"] == "DELIVERED", "a delivery not listed by the row does not move it")

# A row written before consumers were recorded keeps its status.
with SessionLocal() as db:
    db.add(models_action.OutboxEvent(id="legacy_row", project_id="default", action_type_id="plain_action",
                                     payload={"parameters": {}}, status="PENDING", created_at=1))
    db.commit()
    from app import action_outbox
    action_outbox.settle(db, "default", "legacy_row")
    db.commit()
handle = outbox("legacy_row")
truth(handle["status"] == "PENDING" and handle["delivery"] is None, "a legacy row is left as it was", handle)

# ---------------------------------------------------------------------------
# 5. The handle is project-scoped
# ---------------------------------------------------------------------------
use(alpha_viewer)
outbox(ok_id, 404)
outbox(ok_id, 403, project_id="default")
outbox("no_such_row", 404)
use(admin)
outbox(ok_id, 404, project_id="alpha")

print(f"test_action_outbox_delivery: {passed} assertions passed")
