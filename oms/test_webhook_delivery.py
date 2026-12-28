"""Live outbound webhooks deliver (A3 of PLAN_AIP_ROUND_2026-12-25).

A webhook marked `live` is POSTed, signed with HMAC-SHA256 over "<timestamp>.<body>" using a
secret named by `secret_ref` (an environment variable), retried with backoff, dead-lettered
after the last failure and redeliverable. Actions and event subscriptions push to it. A
webhook that is not live answers from its mock response, as it always did, and sends nothing.

A local receiver on 127.0.0.1 stands for the other project; the clock is passed to
`deliver_due`, so no test waits for a real backoff.

Run from oms/:  python test_webhook_delivery.py
"""
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'webhook_delivery.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("WEBHOOK_ALLOWED_HOSTS", None)
os.environ.pop("WEBHOOK_MAX_ATTEMPTS", None)
os.environ.pop("WEBHOOK_RETRY_BASE_SECONDS", None)
SECRET = "test-signing-value-" + hashlib.sha256(os.urandom(16)).hexdigest()[:16]
os.environ["WEBHOOK_SECRET_DEFAULT_TEST"] = SECRET
os.environ["WEBHOOK_SECRET_ALPHA_TEST"] = SECRET

from fastapi.testclient import TestClient  # noqa: E402

from app import models_action, ops_control, platform_core, production_auth  # noqa: E402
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


# ---------------------------------------------------------------------------
# The receiver: scripted answers per path, every request recorded
# ---------------------------------------------------------------------------
SCRIPT = {}      # path -> list of (status, json body); the last entry repeats
RECEIVED = []    # (path, headers, body bytes)
LOCK = threading.Lock()


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with LOCK:
            RECEIVED.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            answers = SCRIPT.get(self.path) or [(200, {"ok": True})]
            status, payload = answers.pop(0) if len(answers) > 1 else answers[0]
        if self.path == "/slow":
            # Answers at once, then trickles its body a byte at a time: each read is quick, the
            # whole answer is not (review finding 7).
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
            return
        data = json.dumps(payload).encode("utf-8")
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
        return [entry for entry in RECEIVED if entry[0] == path]


def verify(headers, body, secret=SECRET):
    """What a receiving project does: recompute the HMAC over "<timestamp>.<body>"."""
    expected = "sha256=" + hmac.new(secret.encode(), headers["x-ontology-timestamp"].encode() + b"." + body,
                                    hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers.get("x-ontology-signature", ""))


ORG = "hook-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-user", "Beta", None, ["editor"], ["view", "edit", "execute"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Hook Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

# ---------------------------------------------------------------------------
# 1. A webhook that is not live is unchanged: the mock answers, nothing is sent
# ---------------------------------------------------------------------------
mock = check(client.post("/connections/webhooks", json={
    "id": "mock_hook", "display_name": "Mock", "mode": "writeback",
    "request_config": {"body_template": {"t": "{title}"}}, "output_parameters": ["external_id"],
    "mock_response": {"status": 201, "body": {"external_id": "EXT-1"}},
}), "create a mock webhook")
truth(mock["live"] is False and mock["url"] is None and mock["secret_configured"] is False,
      "a webhook is not live by default", mock)
invoked = check(client.post("/connections/webhooks/mock_hook/invoke", json={"parameters": {"title": "x"}}), "invoke mock")
truth(invoked["response_status"] == 201 and invoked["extracted_outputs"] == {"external_id": "EXT-1"},
      "the mock still answers", invoked)
side = check(client.post("/connections/webhooks/mock_hook/invoke-side-effect", json={"parameter_sets": [{"title": "a"}]}),
             "mock side effect")
truth(side["succeeded"] == 1 and "queued" not in side, "a mock side effect is unchanged", side)
truth(not RECEIVED, "a mock webhook sent nothing", RECEIVED)
check(client.post("/connections/webhooks/mock_hook/ping"), "a mock webhook cannot be pinged", 409)

# ---------------------------------------------------------------------------
# 2. Making a webhook live needs a url that passes and a secret reference
# ---------------------------------------------------------------------------
check(client.post("/connections/webhooks", json={"id": "bad1", "display_name": "B", "live": True,
                                                 "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}), "live without a url", 422)
check(client.post("/connections/webhooks", json={"id": "bad2", "display_name": "B", "live": True,
                                                 "url": BASE + "/ok"}), "live without a secret_ref", 422)
check(client.post("/connections/webhooks", json={"id": "bad3", "display_name": "B", "live": True,
                                                 "url": BASE + "/ok", "secret_ref": "DATABASE_URL"}),
      "a secret_ref outside WEBHOOK_SECRET_*", 422)
check(client.post("/connections/webhooks", json={"id": "bad4", "display_name": "B", "live": True,
                                                 "url": "ftp://127.0.0.1/x", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}),
      "a non-http url", 422)
check(client.post("/connections/webhooks", json={"id": "bad5", "display_name": "B", "live": True,
                                                 "url": "http://user:pw@127.0.0.1/x", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}),
      "credentials in the url", 422)

hook = check(client.post("/connections/webhooks", json={
    "id": "hook_ok", "display_name": "Trading module", "mode": "side_effect", "live": True,
    "url": BASE + "/ok", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST",
}), "create a live webhook")
truth(hook["live"] is True and hook["secret_ref"] == "WEBHOOK_SECRET_DEFAULT_TEST" and hook["secret_configured"] is True,
      "the API names the variable and says it is set", hook)

# ---------------------------------------------------------------------------
# 3. The secret is never stored or returned
# ---------------------------------------------------------------------------
for label, response in [
    ("create", client.post("/connections/webhooks", json={"id": "hook_secret_probe", "display_name": "P", "live": True,
                                                          "url": BASE + "/probe", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"})),
    ("get", client.get("/connections/webhooks/hook_ok")),
    ("list", client.get("/connections/webhooks")),
    ("patch", client.patch("/connections/webhooks/hook_ok", json={"display_name": "Trading module (live)"})),
]:
    check(response, f"{label} answers")
    truth(SECRET not in response.text, f"the secret is not in the {label} answer")
with SessionLocal() as db:
    row = db.get(W.WhWebhook, "hook_ok")
    stored = json.dumps({c.name: getattr(row, c.name) for c in W.WhWebhook.__table__.columns}, default=str)
    truth(SECRET not in stored, "the secret is not in the webhook's row", stored)

# ---------------------------------------------------------------------------
# 4. A ping is delivered, signed, with the documented headers
# ---------------------------------------------------------------------------
ping = check(client.post("/connections/webhooks/hook_ok/ping"), "ping")
truth(ping["status"] == "delivered" and ping["attempts"] == 1 and ping["last_status_code"] == 200,
      "the ping is delivered inline", ping)
(path, headers, body), = received("/ok")
truth(verify(headers, body), "the signature verifies with the shared secret", headers)
truth(not verify(headers, body, secret="wrong"), "the signature fails with another secret")
truth(not verify(headers, body + b" "), "the signature fails on a changed body")
truth(headers["x-ontology-event"] == "webhook.ping" and headers["x-ontology-delivery"] == ping["id"],
      "event and delivery headers", headers)
truth(headers["content-type"] == "application/json", "a JSON body", headers)
envelope = json.loads(body)
truth(envelope["id"] == ping["id"] and envelope["event"] == "webhook.ping" and envelope["data"] == {"message": "ping"}
      and envelope["webhook_id"] == "hook_ok" and envelope["project_id"] == "default", "the envelope", envelope)
truth(SECRET.encode() not in body, "the secret is not in the body")

# ---------------------------------------------------------------------------
# 5. Retry with backoff, then success; the clock is injected
# ---------------------------------------------------------------------------
check(client.post("/connections/webhooks", json={"id": "hook_flaky", "display_name": "Flaky", "mode": "side_effect",
                                                 "live": True, "url": BASE + "/flaky", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}),
      "create a flaky receiver's webhook")
SCRIPT["/flaky"] = [(500, {"e": 1}), (503, {"e": 2}), (200, {"ok": True})]
flaky = check(client.post("/connections/webhooks/hook_flaky/ping"), "ping the flaky receiver")
truth(flaky["status"] == "pending" and flaky["attempts"] == 1 and flaky["last_error"] == "HTTP 500",
      "the first attempt failed and is scheduled again", flaky)
first_retry = flaky["next_attempt_at"]
truth(first_retry - flaky["attempt_log"][0]["at"] == 30, "the first wait is the 30 second base", flaky)
with SessionLocal() as db:
    truth(W.deliver_due(db, now=first_retry - 1) == [], "nothing is due before the backoff ends")
    second = W.deliver_due(db, now=first_retry)
    truth(len(second) == 1 and second[0]["status"] == "pending" and second[0]["last_error"] == "HTTP 503",
          "the second attempt failed", second)
    truth(second[0]["next_attempt_at"] - first_retry == 60, "the second wait doubles", second)
    third = W.deliver_due(db, now=second[0]["next_attempt_at"])
truth(third[0]["status"] == "delivered" and third[0]["attempts"] == 3 and len(third[0]["attempt_log"]) == 3,
      "the third attempt is delivered, every attempt recorded", third)
truth([entry["status_code"] for entry in third[0]["attempt_log"]] == [500, 503, 200], "the attempt log", third)
flaky_requests = received("/flaky")
truth(len(flaky_requests) == 3 and len({h["x-ontology-delivery"] for _, h, _ in flaky_requests}) == 1,
      "every retry carries the same delivery id", flaky_requests)
truth(all(verify(h, b) for _, h, b in flaky_requests), "every retry is signed afresh")

# ---------------------------------------------------------------------------
# 6. Dead letter after the last failure, visible through the API
# ---------------------------------------------------------------------------
check(client.post("/connections/webhooks", json={"id": "hook_down", "display_name": "Down", "mode": "side_effect",
                                                 "live": True, "url": BASE + "/down", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}),
      "create a down receiver's webhook")
SCRIPT["/down"] = [(500, {"down": True})]
down = check(client.post("/connections/webhooks/hook_down/ping"), "ping the down receiver")
clock = down["next_attempt_at"]
with SessionLocal() as db:
    for _ in range(W.max_attempts() - 1):
        result = W.deliver_due(db, now=clock)
        truth(len(result) == 1, "one due delivery per step", result)
        clock = result[0]["next_attempt_at"] if result[0]["status"] == "pending" else clock + 10_000
truth(result[0]["status"] == "dead_letter" and result[0]["attempts"] == 5, "dead-lettered after 5 attempts", result)
with SessionLocal() as db:
    truth(W.deliver_due(db, now=clock + 10**6) == [], "a dead letter is not retried")
    audited = db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type == "webhooks.delivery.dead_lettered",
        models_action.AuditLog.subject_id == "hook_down").count()
    truth(audited == 1, "the dead letter is audited", audited)
dead = check(client.get("/connections/webhooks/hook_down/deliveries", params={"status": "dead_letter"}), "list dead letters")
truth(dead["count"] == 1 and dead["deliveries"][0]["id"] == down["id"] and len(dead["deliveries"][0]["attempt_log"]) == 5,
      "the dead letter is listed with its attempts", dead)
check(client.get("/connections/webhooks/hook_down/deliveries", params={"status": "lost"}), "an unknown status", 422)
one = check(client.get(f"/connections/webhooks/hook_down/deliveries/{down['id']}"), "get one delivery")
truth(one["status"] == "dead_letter", "one delivery reads back", one)

# ---------------------------------------------------------------------------
# 7. Redeliver a dead letter
# ---------------------------------------------------------------------------
SCRIPT["/down"] = [(204, {})]
again = check(client.post(f"/connections/webhooks/hook_down/deliveries/{down['id']}/redeliver"), "redeliver")
truth(again["status"] == "delivered" and again["attempts"] == 1 and len(again["attempt_log"]) == 6,
      "redelivery starts a fresh count and keeps the history", again)
check(client.post(f"/connections/webhooks/hook_down/deliveries/{down['id']}/redeliver"),
      "a delivered delivery cannot be redelivered", 409)
check(client.post(f"/connections/webhooks/hook_ok/deliveries/{down['id']}/redeliver"),
      "a delivery is reached only through its own webhook", 404)

# ---------------------------------------------------------------------------
# 8. Production: https only, and only hosts on WEBHOOK_ALLOWED_HOSTS
# ---------------------------------------------------------------------------
def refused(url, label, **kwargs):
    try:
        W.validate_webhook_url(url, **kwargs)
    except ValueError as exc:
        truth(True, label)
        return str(exc)
    truth(False, label, f"{url} was accepted")


os.environ["APP_ENV"] = "production"
try:
    os.environ.pop("WEBHOOK_ALLOWED_HOSTS", None)
    refused("https://hooks.example.com/x", "production with no allow-list refuses every host", resolve=False)
    os.environ["WEBHOOK_ALLOWED_HOSTS"] = "hooks.example.com,*.trading.example.net"
    message = refused("https://other.example.org/x", "a host off the allow-list is refused", resolve=False)
    truth("WEBHOOK_ALLOWED_HOSTS" in message, "the refusal names the setting", message)
    refused("http://hooks.example.com/x", "plain http is refused in production", resolve=False)
    W.validate_webhook_url("https://hooks.example.com/x", resolve=False)
    W.validate_webhook_url("https://a.trading.example.net/x", resolve=False)
    truth(True, "allow-listed https hosts pass")
    # An existing live webhook to a host now off the list: the attempt is refused, nothing is sent.
    before = len(received("/ok"))
    with SessionLocal() as db:
        hook_row = db.get(W.WhWebhook, "hook_ok")
        pending = W.enqueue_delivery(db, hook_row, "webhook.ping", {"message": "prod"}, source="ping", now=1000)
        db.commit()
        result = W.deliver_due(db, now=1000, ids=[pending.id])
    truth(result[0]["status"] == "pending" and "https" in (result[0]["last_error"] or ""),
          "a delivery to a refused url fails its attempt", result)
    truth(len(received("/ok")) == before, "and nothing was sent")
finally:
    os.environ["APP_ENV"] = "test"
    os.environ.pop("WEBHOOK_ALLOWED_HOSTS", None)

# ---------------------------------------------------------------------------
# 9. Private networks are refused unless WEBHOOK_ALLOW_PRIVATE_NETWORKS is true
# ---------------------------------------------------------------------------
os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "false"
try:
    for url in ("http://127.0.0.1:9/x", "http://10.0.0.5/x", "http://169.254.169.254/latest", "http://[::1]/x",
                "http://localhost/x"):
        refused(url, f"{url} is refused")
    check(client.post("/connections/webhooks", json={"id": "hook_private", "display_name": "P", "live": True,
                                                     "url": BASE + "/ok", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}),
          "a live webhook to loopback is refused", 422)
    before = len(received("/ok"))
    with SessionLocal() as db:
        retry = W.deliver_due(db, now=1000 + 10**6, ids=[pending.id])
    truth(retry[0]["last_error"] and "Private" in retry[0]["last_error"] and len(received("/ok")) == before,
          "a delivery to a private address is refused before any request", retry)
finally:
    os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"
with SessionLocal() as db:
    settled = W.deliver_due(db, now=1000 + 10**7, ids=[pending.id])
truth(settled[0]["status"] == "delivered", "with private networks allowed again it is delivered", settled)

# ---------------------------------------------------------------------------
# 10. An action's live webhook side effect is delivered when the action applies
# ---------------------------------------------------------------------------
check(client.post("/action-types", json={
    "id": "notify_trader", "display_name": "Notify trader", "description": "",
    "parameters": {"symbol": {"type": "string", "required": True}},
    "rules": {"side_effects": [
        {"type": "webhook", "url": "http://legacy", "webhook_id": "hook_ok", "payload": {"kind": "signal"}},
        {"type": "webhook", "url": "http://legacy", "webhook_id": "mock_hook"},
    ]},
}), "create an action with a live webhook side effect")
before = len(received("/ok"))
applied = check(client.post("/ontology/action-types/notify_trader/execute", json={"parameters": {"symbol": "SPY"}}),
                "execute the action")
truth(applied["side_effects_fired"] == ["webhook", "webhook"] and len(applied["webhook_delivery_ids"]) == 1,
      "one delivery, for the live webhook only", applied)
new = received("/ok")[before:]
truth(len(new) == 1, "the receiver got the action", new)
path, headers, body = new[0]
event = json.loads(body)
truth(verify(headers, body) and headers["x-ontology-event"] == "action.applied", "a signed action.applied", headers)
truth(event["data"]["action_type_id"] == "notify_trader" and event["data"]["parameters"] == {"symbol": "SPY"}
      and event["data"]["action_log_id"] == applied["action_log_id"] and event["data"]["payload"] == {"kind": "signal"},
      "the action's details", event)
with SessionLocal() as db:
    outbox = db.query(models_action.OutboxEvent).filter(models_action.OutboxEvent.action_type_id == "notify_trader",
                                                        models_action.OutboxEvent.project_id == "default").count()
    truth(outbox == 2, "the action outbox rows are still written", outbox)

# ---------------------------------------------------------------------------
# 11. An event subscription with a live webhook target is pushed as events are written
# ---------------------------------------------------------------------------
with SessionLocal() as db:
    platform_core._ensure_tables(db)
check(client.post("/events/subscriptions", json={"id": "sub_bad", "project_id": "alpha", "display_name": "X",
                                                 "target": {"type": "webhook", "webhook_id": "hook_ok"}}),
      "a subscription cannot target another project's webhook", 422)
check(client.post("/events/subscriptions", json={"id": "sub_pull", "project_id": "default", "display_name": "X",
                                                 "filters": {"event_type": "pipeline.failed"},
                                                 "target": {"type": "webhook", "url": "http://elsewhere"}}),
      "a webhook target with no webhook_id is still accepted, pull only", 201)
check(client.post("/events/subscriptions", json={
    "id": "sub_failures", "project_id": "default", "display_name": "Pipeline failures",
    "filters": {"event_type": "pipeline.failed"}, "target": {"type": "webhook", "webhook_id": "hook_ok"},
}), "subscribe a live webhook to pipeline failures", 201)
with SessionLocal() as db:
    ops_control.record_ops_event(db, source="pipeline", event_type="pipeline.failed", severity="high",
                                 title="Load failed", project_id="default", evaluate_alerts=False)
    ops_control.record_ops_event(db, source="pipeline", event_type="pipeline.succeeded", severity="info",
                                 title="Load ok", project_id="default", evaluate_alerts=False)
    ops_control.record_ops_event(db, source="pipeline", event_type="pipeline.failed", severity="high",
                                 title="Other project", project_id="alpha", evaluate_alerts=False)
    db.commit()
    owed = db.query(W.WhDelivery).filter(W.WhDelivery.project_id == "default",
                                         W.WhDelivery.source == "event_subscription").all()
    truth(len(owed) == 1 and owed[0].status == "pending" and owed[0].event_type == "pipeline.failed",
          "only the matching event of the subscription's project is owed", [(o.event_type, o.status) for o in owed])
    before = len(received("/ok"))
    pushed = W.deliver_due(db, ids=[owed[0].id])
truth(pushed[0]["status"] == "delivered", "the pushed event is delivered", pushed)
path, headers, body = received("/ok")[before]
event = json.loads(body)
truth(verify(headers, body) and event["event"] == "pipeline.failed" and event["data"]["subscription_id"] == "sub_failures"
      and event["data"]["event"]["title"] == "Load failed", "the pushed event's envelope", event)
pulled = check(client.post("/events/subscriptions/sub_failures/evaluate"), "the subscription still evaluates")
truth(pulled["match_count"] == 1, "pull is unchanged", pulled)

# ---------------------------------------------------------------------------
# 12. Live side-effect invoke queues; live writeback calls and extracts outputs
# ---------------------------------------------------------------------------
queued = check(client.post("/connections/webhooks/hook_ok/invoke-side-effect",
                           json={"parameter_sets": [{"a": 1}, {"a": 2}]}), "live side-effect invoke")
truth(queued["count"] == 2 and queued["succeeded"] == 2 and queued["queued"] == 0, "both delivered inline", queued)
check(client.post("/connections/webhooks", json={
    "id": "hook_writeback", "display_name": "Ticketing", "mode": "writeback", "live": True,
    "url": BASE + "/tickets", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST", "output_parameters": ["external_id"],
    "request_config": {"body_template": {"title": "{title}"}}, "input_parameters": [{"name": "title", "required": True}],
}), "create a live writeback webhook")
SCRIPT["/tickets"] = [(201, {"external_id": "T-77", "extra": 1})]
wrote = check(client.post("/connections/webhooks/hook_writeback/invoke", json={"parameters": {"title": "Hi"}}),
              "live writeback")
truth(wrote["response_status"] == 201 and wrote["extracted_outputs"] == {"external_id": "T-77"},
      "the receiver's answer is extracted", wrote)
path, headers, body = received("/tickets")[-1]
truth(verify(headers, body) and json.loads(body)["data"]["request"]["body"] == {"title": "Hi"}, "a signed writeback")
SCRIPT["/tickets"] = [(500, {"error": "boom"})]
failed = check(client.post("/connections/webhooks/hook_writeback/invoke", json={"parameters": {"title": "Hi"}}),
               "a failing live writeback is blocking", 422)
truth(failed["detail"]["response_status"] == 500, "its status is reported", failed)

# ---------------------------------------------------------------------------
# 13. Project scope and permissions
# ---------------------------------------------------------------------------
check(client.post("/connections/webhooks", json={"id": "hook_alpha", "project_id": "alpha", "display_name": "Alpha",
                                                 "mode": "side_effect", "live": True, "url": BASE + "/alpha",
                                                 "secret_ref": "WEBHOOK_SECRET_ALPHA_TEST"}), "an alpha webhook")
alpha_ping = check(client.post("/connections/webhooks/hook_alpha/ping"), "ping alpha")
use(alpha_viewer)
listed = check(client.get("/connections/webhooks/hook_alpha/deliveries"), "an alpha viewer lists deliveries")
truth(listed["count"] == 1 and listed["deliveries"][0]["id"] == alpha_ping["id"], "the viewer sees them", listed)
check(client.patch("/connections/webhooks/hook_alpha", json={"live": False}), "a viewer cannot change a webhook", 403)
check(client.post(f"/connections/webhooks/hook_alpha/deliveries/{alpha_ping['id']}/redeliver"),
      "a viewer cannot redeliver", 403)
use(beta)
response = client.get("/connections/webhooks/hook_alpha/deliveries")
truth(response.status_code in (403, 404), "another project cannot list them", response.status_code)
work = check(client.post("/connections/webhooks/workers/run-next", json={"worker_id": "beta-worker"}), "beta worker")
truth(work == {"claimed": False}, "a worker claims nothing outside its projects", work)
use(admin)
check(client.patch("/connections/webhooks/hook_alpha", json={"live": False}), "turn delivery off")
off = check(client.get("/connections/webhooks/hook_alpha"), "read it back")
truth(off["live"] is False, "the webhook is a mock again", off)
check(client.patch("/connections/webhooks/hook_alpha", json={"live": True, "secret_ref": "nope"}),
      "turning it on checks the secret reference", 422)
check(client.patch("/connections/webhooks/hook_alpha", json={"live": None}), "live cannot be cleared to null", 422)

# The worker route attempts what is due.
with SessionLocal() as db:
    hook_row = db.get(W.WhWebhook, "hook_ok")
    due = W.enqueue_delivery(db, hook_row, "webhook.ping", {"message": "worker"}, source="ping")
    due_id = due.id
    db.commit()
work = check(client.post("/connections/webhooks/workers/run-next", json={"worker_id": "w1"}), "the worker runs one")
truth(work["claimed"] is True and work["delivery"]["id"] == due_id and work["delivery"]["status"] == "delivered",
      "the worker delivered it", work)

# ---------------------------------------------------------------------------
# 15. Review findings 4 and 7: only global addresses, pinned connections, bounded attempts
# ---------------------------------------------------------------------------
import socket  # noqa: E402

from app import outbound_guard  # noqa: E402

os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "false"
try:
    for url in ("http://100.64.0.1/x", "http://198.18.0.1/x", "http://[::ffff:127.0.0.1]/x",
                "http://[64:ff9b::a9fe:a9fe]/x", "http://0.0.0.0/x", "http://224.0.0.1/x", "http://192.0.0.8/x"):
        refused(url, f"{url} is refused (not globally routable)")
    truth(outbound_guard.address_allowed("93.184.216.34", False) and outbound_guard.address_allowed("2606:4700::1111", False),
          "public addresses are allowed")
finally:
    os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"

# A name that answers a public address to the check and loopback to the connection.
PORT = server.server_address[1]
ANSWERS = []
real_getaddrinfo = socket.getaddrinfo


def scripted_getaddrinfo(host, port, *args, **kwargs):
    if host == "rebind.example":
        ip = ANSWERS.pop(0) if len(ANSWERS) > 1 else ANSWERS[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    return real_getaddrinfo(host, port, *args, **kwargs)


socket.getaddrinfo = scripted_getaddrinfo
try:
    ANSWERS[:] = ["93.184.216.34"]
    use(admin)
    check(client.post("/connections/webhooks", json={
        "id": "hook_rebind", "display_name": "Rebind", "mode": "side_effect", "live": True,
        "url": f"http://rebind.example:{PORT}/ok", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}), "a live webhook on a public name")
    os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "false"
    before = len(received("/ok"))
    with SessionLocal() as db:
        hook_row = db.get(W.WhWebhook, "hook_rebind")
        rebind = W.enqueue_delivery(db, hook_row, "webhook.ping", {"message": "rebind"}, source="ping", now=5000)
        db.commit()
        ANSWERS[:] = ["93.184.216.34", "127.0.0.1"]  # the check sees public, the connection loopback
        result = W.deliver_due(db, now=5000, ids=[rebind.id])
    truth(result[0]["status"] == "pending" and "Private" in (result[0]["last_error"] or "")
          and len(received("/ok")) == before,
          "a name re-pointed at loopback between check and connect is refused at connect; nothing sent", result)
    os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"
    ANSWERS[:] = ["127.0.0.1"]
    with SessionLocal() as db:
        result = W.deliver_due(db, now=5000 + 10**6, ids=[rebind.id])
    truth(result[0]["status"] == "delivered" and received("/ok")[-1][1].get("host") == f"rebind.example:{PORT}",
          "the pinned connection goes to the checked address and keeps the Host header", result)
finally:
    socket.getaddrinfo = real_getaddrinfo
    os.environ["WEBHOOK_ALLOW_PRIVATE_NETWORKS"] = "true"

# A receiver that trickles its answer cannot hold an attempt past its timeout (and the lease).
check(client.post("/connections/webhooks", json={
    "id": "hook_slow", "display_name": "Slow", "mode": "side_effect", "live": True,
    "url": BASE + "/slow", "secret_ref": "WEBHOOK_SECRET_DEFAULT_TEST"}), "a live webhook to a slow receiver")
with SessionLocal() as db:
    slow = W.enqueue_delivery(db, db.get(W.WhWebhook, "hook_slow"), "webhook.ping", {}, source="ping", now=6000)
    db.commit()
    started = time.monotonic()
    result = W.deliver_due(db, now=6000, ids=[slow.id], timeout=1)
    elapsed = time.monotonic() - started
truth(result[0]["status"] == "pending" and "Timeout" in (result[0]["last_error"] or "") and elapsed < 3,
      f"a 10 s trickle is cut at the 1 s deadline ({elapsed:.2f}s)", result)

# Only so much of an answer is read.
answer = outbound_guard.post_bounded(BASE + "/big", b"{}", {"Content-Type": "application/json"}, deadline_seconds=5,
                                     max_bytes=1000, allow_private=True, refusal="no")
truth(not answer.truncated and json.loads(answer.content) == {"ok": True}, "a small answer is read whole")
SCRIPT["/big"] = [(200, {"blob": "x" * 400_000})]
answer = outbound_guard.post_bounded(BASE + "/big", b"{}", {"Content-Type": "application/json"}, deadline_seconds=5,
                                     max_bytes=1000, allow_private=True, refusal="no")
truth(answer.truncated and len(answer.content) == 1000, "a large answer is cut at the cap")
SCRIPT["/tickets"] = [(201, {"external_id": "T-78", "blob": "x" * 400_000})]
big = check(client.post("/connections/webhooks/hook_writeback/invoke", json={"parameters": {"title": "Big"}}),
            "a writeback answer over WEBHOOK_MAX_RESPONSE_BYTES", 422)
with SessionLocal() as db:
    stored = db.get(W.WhExecution, big["detail"]["execution_id"])
    truth(big["detail"]["response_status"] == 502 and len(json.dumps(stored.response_payload)) < 2000,
          "an oversized answer fails the writeback and is not stored", big)

# The outcome is written only while the claim holds: a worker whose lease was taken over
# leaves the row to the worker that now holds it.
with SessionLocal() as db:
    lost = W.enqueue_delivery(db, db.get(W.WhWebhook, "hook_ok"), "webhook.ping", {"message": "lease"}, source="ping",
                              now=7000)
    db.commit()
    lost_id = lost.id
real_attempt = W._attempt


def attempt_then_lose_lease(webhook, row, now, timeout):
    outcome = real_attempt(webhook, row, now, timeout)
    with SessionLocal() as other:  # another worker reclaims after the lease ran out
        other.query(W.WhDelivery).filter(W.WhDelivery.id == row.id).update(
            {"attempts": row.attempts + 1, "lease_expires_at": now + 10**5}, synchronize_session=False)
        other.commit()
    return outcome


W._attempt = attempt_then_lose_lease
try:
    with SessionLocal() as db:
        outcome = W.deliver_due(db, now=7000, ids=[lost_id])
finally:
    W._attempt = real_attempt
with SessionLocal() as db:
    kept = db.get(W.WhDelivery, lost_id)
    truth(outcome == [] and kept.status == "delivering" and kept.attempts == 2 and not (kept.attempt_log or []),
          "a worker that lost its claim writes nothing over the new holder's", (kept.status, kept.attempts))

app.dependency_overrides.clear()
server.shutdown()
print(f"Live webhook delivery verified: {passed} assertions passed.")
