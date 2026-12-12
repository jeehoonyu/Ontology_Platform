"""A hashed token's stored marker is not a credential.

issue_token keeps only the non-secret marker "hashed:<id>" in
admin_api_tokens.token, and GET /admin/tokens lists every id. find_token's legacy
plaintext lookup used to match that marker, so presenting the string
"hashed:<id>" authenticated as the token's principal with its scopes, and the
legacy rehash then overwrote token_hash with the marker's digest, so the real
secret stopped working. The bearer path and /admin/tokens/validate both go
through find_token, so both are probed, and so is a genuine legacy plaintext row,
whose lookup the fix had to keep.
"""
import hashlib
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'token_marker.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import admin_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def digest(secret):
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def stored(token_id):
    with SessionLocal() as db:
        row = db.get(admin_auth.ApiToken, token_id)
        return row.token, row.token_hash


def as_bearer(path, secret):
    """In AUTH_MODE=oidc, where a bearer token is the caller's whole identity."""
    os.environ["AUTH_MODE"] = "oidc"
    try:
        return client.get(path, headers={"Authorization": f"Bearer {secret}"})
    finally:
        os.environ["AUTH_MODE"] = "local"


def validate(secret):
    response = client.post("/admin/tokens/validate", json={"token": secret})
    assert response.status_code == 200, f"validate: {response.status_code} {response.text[:500]}"
    return response.json()


# --- a token issued the normal way --------------------------------------------
response = client.post("/admin/service-accounts", json={"id": "marker-worker", "display_name": "Marker Worker", "organization_id": "local"})
check(response.status_code == 201, f"create service account: {response.status_code} {response.text[:300]}")
response = client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "marker-worker", "scopes": ["view"]})
check(response.status_code == 201, f"issue token: {response.status_code} {response.text[:300]}")
issued = response.json()
token_id, secret = issued["id"], issued["token"]
marker = f"hashed:{token_id}"
check(stored(token_id) == (marker, digest(secret)), "issued token stores the marker and the secret's digest")
listed = client.get("/admin/tokens?principal_id=marker-worker").json()
check([row["id"] for row in listed] == [token_id], "GET /admin/tokens hands out the id the marker is built from")

# --- the marker, presented as the secret, is refused everywhere ----------------
response = as_bearer("/auth/session", marker)
check(response.status_code == 401, f"bearer hashed:<id> is refused by /auth/session: {response.status_code} {response.text[:300]}")
response = as_bearer("/ui-state/favorites", marker)
check(response.status_code == 401, f"bearer hashed:<id> is refused by the authorization middleware: {response.status_code} {response.text[:300]}")
check(stored(token_id) == (marker, digest(secret)), "bearer hashed:<id> leaves the stored token and its token_hash unchanged")
result = validate(marker)
check(result == {"valid": False, "reason": "unknown token"}, f"/admin/tokens/validate refuses hashed:<id>: {result}")
check(stored(token_id) == (marker, digest(secret)), "validating hashed:<id> leaves the stored token and its token_hash unchanged")

# --- the real secret still works, and its digest is still the one stored -------
response = as_bearer("/auth/session", secret)
check(response.status_code == 200 and response.json()["principal_id"] == "marker-worker",
      f"bearer real secret still authenticates: {response.status_code} {response.text[:300]}")
response = as_bearer("/ui-state/favorites", secret)
check(response.status_code == 200, f"bearer real secret passes the authorization middleware: {response.status_code} {response.text[:300]}")
result = validate(secret)
check(result.get("valid") is True and result.get("principal_id") == "marker-worker", f"/admin/tokens/validate accepts the real secret: {result}")
check(stored(token_id) == (marker, digest(secret)), "real token's token_hash is unchanged after every probe")

# --- a legacy plaintext row still authenticates, migrates, and then refuses its marker
legacy_secret = "legacy-plaintext-secret"
with SessionLocal() as db:
    db.add(admin_auth.ApiToken(id="legacy-1", token=legacy_secret, principal_type="service_account", principal_id="marker-worker",
                               scopes=["view"], expires_at=None, revoked=False, created_at=1))
    db.commit()
response = as_bearer("/ui-state/favorites", legacy_secret)
check(response.status_code == 200, f"legacy plaintext token still authenticates: {response.status_code} {response.text[:300]}")
check(stored("legacy-1") == ("hashed:legacy-1", digest(legacy_secret)), "legacy plaintext token is migrated to a marker and a digest on use")
response = as_bearer("/auth/session", "hashed:legacy-1")
check(response.status_code == 401, f"migrated legacy token refuses its marker: {response.status_code} {response.text[:300]}")
check(validate("hashed:legacy-1").get("valid") is False, "/admin/tokens/validate refuses the migrated legacy token's marker")
check(stored("legacy-1") == ("hashed:legacy-1", digest(legacy_secret)), "migrated legacy token's token_hash is unchanged after its marker is refused")
response = as_bearer("/auth/session", legacy_secret)
check(response.status_code == 200, f"migrated legacy token still authenticates by its secret: {response.status_code} {response.text[:300]}")

print(f"Hashed token markers refused: {passed} assertions passed.")
