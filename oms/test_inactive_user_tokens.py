"""A deactivated user's API token stops working everywhere, not only at the validate route.

`POST /admin/users/{id}/status` answers that tokens are invalid while the account is inactive,
and `/admin/tokens/validate` agreed, but bearer authentication (`_bearer_principal`) checked
only revocation and expiry. A deactivated administrator's token kept every scope: it could mint
new service-account tokens and reactivate its own account. Both paths now ask one rule,
`admin_auth.token_refusal`.
"""
import os
import tempfile
import time
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'inactive_user_tokens.db')}"
os.environ["AUTH_MODE"] = "oidc"
os.environ["APP_ENV"] = "test"
os.environ["OIDC_ISSUER"] = "https://idp.invalid"
os.environ["OIDC_CLIENT_ID"] = "inactive-tokens"

from fastapi.testclient import TestClient  # noqa: E402
from app import admin_auth, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:400]}")
    return response.json() if response.content else {}


# An administrator's session, seeded as a sign-in would write it.
sid = uuid.uuid4().hex
now = int(time.time())
with SessionLocal() as db:
    db.add(production_auth.AuthSession(id=sid, principal_id="admin-1", email=None, display_name="Admin",
                                       roles=["administrator"], claims={}, created_at=now,
                                       expires_at=now + 3600, last_seen_at=now))
    db.commit()
ADMIN = {"Cookie": f"{production_auth.SESSION_COOKIE}={sid}"}

ok(client.post("/admin/users", headers=ADMIN, json={"id": "carol", "username": "carol", "display_name": "Carol"}),
   "create carol", 201)
secret = ok(client.post("/admin/tokens", headers=ADMIN, json={
    "principal_type": "user", "principal_id": "carol", "scopes": ["view", "edit", "administer"]}), "issue carol a token", 201)["token"]
CAROL = {"Authorization": f"Bearer {secret}"}
ok(client.post("/admin/service-accounts", headers=ADMIN, json={"id": "sa-ops", "display_name": "Ops"}), "create sa-ops", 201)
service_secret = ok(client.post("/admin/tokens", headers=ADMIN, json={
    "principal_type": "service_account", "principal_id": "sa-ops", "scopes": ["view"]}), "issue sa-ops a token", 201)["token"]
SERVICE = {"Authorization": f"Bearer {service_secret}"}

check(ok(client.get("/auth/session", headers=CAROL), "carol's token, active")["principal_id"] == "carol",
      "an active user's token signs in")
ok(client.get("/admin/users", headers=CAROL), "an active administrator's token reads the directory")

ok(client.post("/admin/users/carol/status", headers=ADMIN, json={"status": "inactive"}), "deactivate carol")
check(client.get("/auth/session", headers=CAROL).status_code == 401, "an inactive user's token signs nobody in")
check(client.get("/admin/users", headers=CAROL).status_code == 401, "an inactive user's token reads nothing")
check(client.post("/admin/service-accounts", headers=CAROL, json={"id": "sa-by-carol", "display_name": "x"}).status_code == 401,
      "an inactive user's token creates nothing")
check(client.post("/admin/users/carol/status", headers=CAROL, json={"status": "active"}).status_code == 401,
      "an inactive user's token cannot reactivate its own account")
validated = ok(client.post("/admin/tokens/validate", headers=ADMIN, json={"token": secret}), "validate carol's token")
check(validated == {"valid": False, "reason": "principal inactive"}, "validate gives the same answer", validated)
check(ok(client.get("/auth/session", headers=SERVICE), "a service account's token")["principal_id"] == "sa-ops",
      "a service account's token is not a user's and still works")
with SessionLocal() as db:
    check(db.get(admin_auth.ServiceAccount, "sa-by-carol") is None, "nothing was created by the refused token")

ok(client.post("/admin/users/carol/status", headers=ADMIN, json={"status": "active"}), "reactivate carol")
check(ok(client.get("/auth/session", headers=CAROL), "carol's token, reactivated")["principal_id"] == "carol",
      "the token works again once the account is active: deactivation does not revoke it")

# The rule is one rule: revoked and expired tokens are refused by both paths too.
spare = ok(client.post("/admin/tokens", headers=ADMIN, json={
    "principal_type": "user", "principal_id": "carol", "scopes": ["view"]}), "issue carol a second token", 201)
ok(client.post(f"/admin/tokens/{spare['id']}/revoke", headers=ADMIN), "revoke the second token")
check(client.get("/auth/session", headers={"Authorization": f"Bearer {spare['token']}"}).status_code == 401,
      "a revoked token signs nobody in")
check(ok(client.post("/admin/tokens/validate", headers=ADMIN, json={"token": spare["token"]}), "validate revoked")["reason"] == "revoked",
      "validate calls it revoked")
with SessionLocal() as db:
    token = admin_auth.find_token(db, secret)
    check(admin_auth.token_refusal(db, token) is None, "an active user's token has no refusal")
    token.expires_at = int(time.time()) - 1
    db.commit()
check(client.get("/auth/session", headers=CAROL).status_code == 401, "an expired token signs nobody in")
check(ok(client.post("/admin/tokens/validate", headers=ADMIN, json={"token": secret}), "validate expired")["reason"] == "expired",
      "validate calls it expired")

print(f"Inactive user tokens verified: {passed} assertions passed")
