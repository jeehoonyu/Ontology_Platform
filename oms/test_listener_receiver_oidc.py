"""Inbound webhook delivery reaches its handler under AUTH_MODE=oidc, and nothing else does.

`POST /listeners/{id}/events` authenticates the *sender* with the listener's own HMAC,
bearer or API-key secret, because an external system has no platform principal. The
authorization middleware asked for one anyway in oidc mode -- production's only mode -- so
every real delivery got a 401 before the handler could check its signature, and a bearer
listener's secret was read as a platform token and refused. This pins the narrow pass-through:
POST to exactly that shape reaches the handler, which still refuses a bad signature, and every
other path, including GET on the same events URL, still needs a principal.
"""
import hashlib
import json
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'listener_oidc.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, production_auth, webhooks_ops  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


with SessionLocal() as db:
    db.add(models.DataAsset(id="inbound-asset", display_name="Inbound", description="seed",
                            records=[], project_id="default", created_at=1, updated_at=1))
    db.add(webhooks_ops.WhListener(id="ln-hmac", project_id="default", display_name="HMAC",
                                   auth_type="hmac", auth_secret="shh",
                                   target_asset_id="inbound-asset", event_schema={}, created_at=1))
    db.add(webhooks_ops.WhListener(id="ln-bearer", project_id="default", display_name="Bearer",
                                   auth_type="bearer", auth_secret="listener-secret",
                                   target_asset_id="inbound-asset", event_schema={}, created_at=1))
    db.commit()

# The pass-through is exactly POST on the receiver shape.
check(production_auth.sender_authenticated("POST", "/listeners/ln-hmac/events"), "legacy path")
check(production_auth.sender_authenticated("POST", "/api/v1/listeners/ln-hmac/events"), "v1 twin")
check(not production_auth.sender_authenticated("GET", "/listeners/ln-hmac/events"),
      "listing events is not a delivery")
check(not production_auth.sender_authenticated("POST", "/listeners/ln-hmac"), "the listener itself")
check(not production_auth.sender_authenticated("POST", "/listeners/a/b/events"), "no nested ids")
check(not production_auth.sender_authenticated("POST", "/x/listeners/a/events"), "anchored at the start")

client = TestClient(app)
os.environ["AUTH_MODE"] = "oidc"
try:
    body = json.dumps({"event_id": "e1", "value": 1}).encode("utf-8")
    signature = hashlib.sha256(b"shh" + body).hexdigest()
    for path in ("/listeners/ln-hmac/events", "/api/v1/listeners/ln-hmac/events"):
        response = client.post(path, content=body,
                               headers={"x-signature": signature, "content-type": "application/json"})
        check(response.status_code == 200, f"a signed delivery to {path} reaches the handler",
              (response.status_code, response.text[:200]))
        check(response.json().get("processing_status") == "persisted", "and is persisted",
              response.text[:200])

    wrong = client.post("/listeners/ln-hmac/events", content=body,
                        headers={"x-signature": "deadbeef", "content-type": "application/json"})
    check(wrong.status_code == 401, "the handler still refuses a bad signature", wrong.status_code)
    check("Authentication required" not in wrong.text,
          "and the refusal is the handler's, not the middleware's", wrong.text[:200])

    bearer = client.post("/listeners/ln-bearer/events", json={"event_id": "e2"},
                         headers={"authorization": "Bearer listener-secret"})
    check(bearer.status_code == 200,
          "a bearer listener's secret is checked by the handler, not read as a platform token",
          (bearer.status_code, bearer.text[:200]))

    listing = client.get("/listeners/ln-hmac/events")
    check(listing.status_code == 401, "listing a listener's events still needs a principal",
          listing.status_code)
    other = client.post("/listeners", json={})
    check(other.status_code == 401, "creating a listener still needs a principal", other.status_code)
finally:
    os.environ["AUTH_MODE"] = "local"

with SessionLocal() as db:
    asset = db.get(models.DataAsset, "inbound-asset")
    check(len(asset.records) == 3, "three accepted deliveries, the refused one appended nothing",
          len(asset.records))

print(f"Inbound listener delivery under oidc verified: {passed} assertions passed.")
