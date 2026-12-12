"""A sign-in's audit row names its session by digest, never by the cookie that is the session.

`oidc_callback` wrote `AuditLog(subject_id=session.id)`, and `session.id` is the whole value of
the `ontology_session` cookie. `/audit-logs` then listed those rows to any signed-in viewer, so
a viewer could read an administrator's cookie off the audit log and replay it to become them.
(Rows naming no project are now read by administrators only; see test_audit_log_scope.py.)
Logout wrote the presented cookie the same way. Both now record `sha256:<hex>` of the id, which
still pairs a session's start with its end and cannot be presented as a cookie.

The three identity-provider calls are stubbed; the sign-in, session and audit code is real.
"""
import hashlib
import json
import os
import tempfile
import time
import urllib.parse

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'auth_session_audit.db')}"
os.environ["AUTH_MODE"] = "oidc"
os.environ["APP_ENV"] = "test"
os.environ["OIDC_ISSUER"] = "https://idp.invalid"
os.environ["OIDC_CLIENT_ID"] = "session-audit"
os.environ.pop("OIDC_DEFAULT_ROLE", None)

from fastapi.testclient import TestClient  # noqa: E402
from app import event_outbox, models_action, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


CLAIMS = {}
production_auth._discovery = lambda: {"authorization_endpoint": "https://idp.invalid/auth",
                                      "token_endpoint": "https://idp.invalid/token",
                                      "jwks_uri": "https://idp.invalid/jwks"}
production_auth._post_form = lambda url, payload: {"id_token": "stub"}
production_auth._validate_id_token = lambda id_token, discovery, nonce: dict(CLAIMS, nonce=nonce, exp=int(time.time()) + 3600)


def sign_in(claims):
    CLAIMS.clear()
    CLAIMS.update(claims)
    browser = TestClient(app, follow_redirects=False)
    login = browser.get("/auth/login")
    check(login.status_code in (302, 303, 307), f"{claims['sub']} starts sign-in", login.text[:200])
    state = urllib.parse.parse_qs(urllib.parse.urlsplit(login.headers["location"]).query)["state"][0]
    callback = browser.get(f"/auth/callback?code=abc&state={state}")
    check(callback.status_code in (302, 303, 307), f"{claims['sub']} completes sign-in", callback.text[:200])
    cookie = browser.cookies.get(production_auth.SESSION_COOKIE)
    check(bool(cookie), f"{claims['sub']} holds a session cookie")
    return browser, cookie


def reference(session_id):
    return "sha256:" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()


admin, admin_sid = sign_in({"sub": "alice-admin", "name": "Alice", "roles": ["administrator"]})
viewer, viewer_sid = sign_in({"sub": "bob", "name": "Bob"})
check(viewer.get("/auth/session").json().get("permissions") == ["view"], "bob signs in as a viewer")

# Sign-in rows name no project, so only an administrator reads them, and they name no
# session by its cookie. A viewer reads none of them.
searched = admin.get("/audit-logs/search", params={"event_type": "auth.session.created"})
check(searched.status_code == 200, "an administrator searches the audit log", searched.text[:300])
created = {row["actor"]: row for row in searched.json()["results"]}
check(created["alice-admin"]["subject_id"] == reference(admin_sid), "alice's sign-in is named by digest", created)
check(created["bob"]["subject_id"] == reference(viewer_sid), "bob's sign-in is named by digest", created)
viewer_search = viewer.get("/audit-logs/search", params={"event_type": "auth.session.created"})
check(viewer_search.status_code == 200 and viewer_search.json()["results"] == [],
      "a viewer reads no sign-in rows", viewer_search.text[:300])
listed = viewer.get("/audit-logs")
check(listed.status_code == 200, "a viewer lists the audit log", listed.text[:300])
check(not any(row["subject_type"] == "auth_session" for row in listed.json()), "a viewer's list holds no sign-in rows")
admin_listed = admin.get("/audit-logs")
for label, body in (("search", searched.text), ("list", listed.text), ("administrator list", admin_listed.text)):
    check(admin_sid not in body and viewer_sid not in body, f"the audit {label} carries a live session cookie")

# The digest is not a cookie: presented as one, it signs nobody in.
stranger = TestClient(app, follow_redirects=False)
replayed = stranger.get("/auth/session", headers={"Cookie": f"{production_auth.SESSION_COOKIE}={created['alice-admin']['subject_id']}"})
check(replayed.status_code == 401, "the listed reference replayed as a cookie is refused", replayed.text[:300])
check(admin.get("/auth/session").json().get("principal_id") == "alice-admin", "alice's own cookie still signs her in")

# Logout records the same reference, so start and end still pair, and no cookie.
ended = admin.post("/auth/logout", json={"all_sessions": False})
check(ended.status_code == 200 and ended.json()["ended"] == 1, "alice signs out", ended.text[:300])
with SessionLocal() as db:
    rows = db.query(models_action.AuditLog).filter(models_action.AuditLog.subject_type == "auth_session").all()
    by_event = {}
    for row in rows:
        by_event.setdefault(row.event_type, []).append(row)
    check([row.subject_id for row in by_event.get("auth.session.ended", [])] == [reference(admin_sid)],
          "alice's sign-out is named by the same digest as her sign-in", [r.subject_id for r in rows])
    everything = json.dumps([[r.subject_id, r.payload, r.actor] for r in db.query(models_action.AuditLog).all()], default=str)
    check(admin_sid not in everything and viewer_sid not in everything, "no audit row anywhere holds a session cookie")
    # An audit row is copied into the event outbox as it is written, and from there into the event
    # log and any broker; a viewer of the project reads both. The copy must carry the same digest.
    copies = {model.__tablename__: [{column.name: getattr(row, column.name) for column in model.__table__.columns}
                                    for row in db.query(model).all()]
              for model in (event_outbox.EventOutbox, event_outbox.PlatformEventLog)}
    outboxed = [row["aggregate_id"] for row in copies["event_outbox"] if row["aggregate_type"] == "auth_session"]
    check(reference(admin_sid) in outboxed and reference(viewer_sid) in outboxed,
          "the outbox copies each session row under its digest", outboxed)
    copied = json.dumps(copies, default=str)
    check(admin_sid not in copied and viewer_sid not in copied, "no outbox or event-log row holds a session cookie")

# A logout that presents no session records none.
anonymous = TestClient(app, follow_redirects=False).post("/auth/logout", json={"all_sessions": False})
check(anonymous.status_code == 200 and anonymous.json()["ended"] == 0, "a logout with no session ends none")
with SessionLocal() as db:
    last = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "auth.session.ended",
                                                   models_action.AuditLog.actor == "anonymous").all()
    check([row.subject_id for row in last] == ["none"], "a logout with no session names none", [r.subject_id for r in last])

print(f"Session audit references verified: {passed} assertions passed")
