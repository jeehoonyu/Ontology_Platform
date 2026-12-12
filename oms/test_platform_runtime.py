"""Versioned artifacts, leases, job evidence, and local auth boundary."""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'platform_runtime.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    assert response.status_code == expect, f"{label}: {response.status_code} {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


session = ok(client.get("/auth/session"), "local auth session")
assert session["authenticated"] and "*" in session["permissions"], session

artifact = ok(client.post("/artifacts", json={
    "id": "pipeline_asset_reliability",
    "artifact_type": "pipeline",
    "display_name": "Asset reliability pipeline",
    "state": {
        "nodes": [
            {"id": "input", "type": "dataset_input"},
            {"id": "output", "type": "dataset_output"},
        ],
        "edges": [{"source": "input", "target": "output"}],
    },
    "layout": {"input": {"x": 40, "y": 100}, "output": {"x": 420, "y": 100}},
}), "create artifact", 201)
assert artifact["current_revision"] == 1 and artifact["validation"]["status"] == "PASS", artifact

lease = ok(client.post("/artifacts/pipeline_asset_reliability/leases", json={"ttl_seconds": 120}), "acquire lease")
assert lease["token"], lease

updated = ok(client.patch("/artifacts/pipeline_asset_reliability", json={
    "expected_lock_version": artifact["lock_version"],
    "lease_token": lease["token"],
    "state": {
        "nodes": [
            {"id": "input", "type": "dataset_input"},
            {"id": "filter", "type": "filter"},
            {"id": "output", "type": "dataset_output"},
        ],
        "edges": [
            {"source": "input", "target": "filter"},
            {"source": "filter", "target": "output"},
        ],
    },
    "message": "Add risk filter",
}), "update artifact")
assert updated["current_revision"] == 2 and updated["lock_version"] == 2, updated

conflict = client.patch("/artifacts/pipeline_asset_reliability", json={
    "expected_lock_version": 1,
    "lease_token": lease["token"],
    "message": "stale update",
})
assert conflict.status_code == 409, conflict.text
passed += 1

published = ok(client.post("/artifacts/pipeline_asset_reliability/publish", json={
    "expected_lock_version": updated["lock_version"],
}), "publish artifact")
assert published["status"] == "PUBLISHED" and published["published_revision"] == 2, published

versions = ok(client.get("/artifacts/pipeline_asset_reliability/versions"), "list versions")
assert [row["revision"] for row in versions] == [2, 1], versions

diff = ok(client.get("/artifacts/pipeline_asset_reliability/diff?from_revision=1&to_revision=2"), "diff versions")
assert any(change["path"] == "/nodes" for change in diff["changed"]), diff

restored = ok(client.post("/artifacts/pipeline_asset_reliability/versions/1/restore"), "restore version")
assert restored["current_revision"] == 3 and restored["status"] == "DRAFT", restored

job = ok(client.post("/jobs", json={"job_type": "pipeline.preview", "subject_type": "artifact", "subject_id": artifact["id"]}), "create job", 201)
assert job["status"] == "QUEUED", job
cancelled = ok(client.post(f"/jobs/{job['id']}/cancel"), "cancel job")
assert cancelled["status"] == "CANCELLED", cancelled
retried = ok(client.post(f"/jobs/{job['id']}/retry"), "retry job")
assert retried["status"] == "QUEUED" and retried["attempt"] == 2, retried
detail = ok(client.get(f"/jobs/{job['id']}"), "job detail")
assert [event["event_type"] for event in detail["events"]] == ["job.queued", "job.cancelled", "job.retried"], detail

events = client.get(f"/events/stream?job_id={job['id']}&once=true")
assert events.status_code == 200 and "event: job.queued" in events.text and "text/event-stream" in events.headers["content-type"], events.text
passed += 1

migrations = ok(client.get("/system/migrations"), "migration history")
assert migrations["current_version"] >= 4, migrations

ok(client.post("/data-assets", json={
    "id": "adopt_input", "display_name": "Adopt input", "kind": "dataset", "asset_schema": {}, "records": [{"id": "1"}],
}), "create adoption input")
ok(client.post("/pipeline-builder/graphs", json={
    "id": "adopt_graph", "display_name": "Adopt graph",
    "nodes": [{"id": "input", "type": "input_dataset", "config": {"asset_id": "adopt_input"}}], "edges": [],
}), "create adoption graph", 201)
adopted = ok(client.post("/artifacts/adopt", json={"resource_type": "pipeline_builder_graph", "resource_id": "adopt_graph"}), "adopt pipeline graph", 201)
assert adopted["artifact_type"] == "pipeline" and adopted["state"]["nodes"][0]["data"]["nodeType"] == "input_dataset", adopted

# Production boundary: OIDC mode rejects anonymous requests and enforces the
# role-derived permission set for an authenticated viewer session.
from app.database import SessionLocal  # noqa: E402
from app.production_auth import AuthSession, SESSION_COOKIE  # noqa: E402

os.environ["APP_ENV"] = "production"
os.environ["AUTH_MODE"] = "oidc"
os.environ["OIDC_ISSUER"] = "https://id.example.test/realms/ontology"
os.environ["OIDC_CLIENT_ID"] = "ontology-platform"
client.cookies.clear()
ok(client.get("/artifacts"), "production anonymous denied", expect=401)
with SessionLocal() as db:
    now = int(time.time())
    db.add(AuthSession(
        id="viewer_session",
        principal_id="viewer@example.test",
        email="viewer@example.test",
        display_name="Pilot Viewer",
        roles=["viewer"],
        claims={},
        created_at=now,
        expires_at=now + 300,
        last_seen_at=now,
    ))
    db.commit()
client.cookies.set(SESSION_COOKIE, "viewer_session")
ok(client.get("/artifacts"), "production viewer read")
ok(client.post("/artifacts", json={
    "artifact_type": "workshop",
    "display_name": "Forbidden edit",
    "state": {"widgets": []},
}), "production viewer edit denied", expect=403)
ok(client.post("/jobs", json={
    "job_type": "pipeline.preview",
}), "production viewer execution denied", expect=403)

# The inbox through OIDC sessions (GOAL_HOME H8a): the server says per row who may acknowledge, so
# the Notifications popover disables what it would refuse. A viewer may not, and is refused; an
# editor in the notification's project may.
from app import ops_control  # noqa: E402

with SessionLocal() as db:
    now = int(time.time())
    ops_control._ensure_tables(db)
    db.add(ops_control.OpsNotification(id="oidc_note", project_id="default", recipient="workspace", severity="info",
                                       title="OIDC notice", source="ops", status="UNREAD", payload={}, created_at=now))
    for session_id, role in (("inbox_viewer", "viewer"), ("inbox_editor", "editor")):
        db.add(AuthSession(id=session_id, principal_id=f"{session_id}@example.test", email=f"{session_id}@example.test",
                           display_name=session_id, roles=[role], claims={"project_ids": ["default"]},
                           created_at=now, expires_at=now + 300, last_seen_at=now))
    db.commit()


def oidc_note(session_id):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session_id)
    page = ok(client.get("/ops/inbox"), f"{session_id}'s inbox")
    return page, next(row for row in page["notifications"] if row["id"] == "oidc_note")


page, row = oidc_note("inbox_viewer")
assert ok(client.get("/auth/session"), "the OIDC viewer's session")["permissions"] == ["view"], "the OIDC viewer holds more than view"
assert row["can_acknowledge"] is False, "an OIDC viewer is offered Acknowledge"
refused = client.post("/ops/inbox/oidc_note/ack")
assert refused.status_code == 403 and "Permission 'edit' is required" in refused.text, f"the OIDC viewer's acknowledge answered {refused.status_code} {refused.text[:200]}"
assert oidc_note("inbox_viewer")[0]["unacknowledged"] == page["unacknowledged"], "a refused acknowledge lowered the count"
assert oidc_note("inbox_editor")[1]["can_acknowledge"] is True, "an OIDC editor is refused Acknowledge"
passed += 5
client.cookies.clear()

# Approvals through OIDC sessions (GOAL_HOME A10a): the server says per row who may decide, by both
# of the decision route's gates. A viewer may not, and is refused; edit is not approve, so an editor
# may not either; an approver in the approval's project may.
from app import models, models_action  # noqa: E402

with SessionLocal() as db:
    now = int(time.time())
    db.add(models.ActionType(id="oidc_action", project_id="default", display_name="OIDC action", description=None,
                             parameters={}, rules={"requires_approval": True}))
    db.flush()
    db.add(models_action.ApprovalRequest(id="oidc_approval", project_id="default", action_type_id="oidc_action",
                                         requester="oidc-requester", parameters={}, status="PENDING", created_at=now))
    db.add(AuthSession(id="approvals_approver", principal_id="approvals_approver@example.test", email="approvals_approver@example.test",
                       display_name="approvals_approver", roles=["approver"], claims={"project_ids": ["default"]},
                       created_at=now, expires_at=now + 300, last_seen_at=now))
    db.commit()


def oidc_approval(session_id):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session_id)
    page = ok(client.get("/approvals?status=PENDING&limit=500"), f"{session_id}'s open approvals")
    return page, next(row for row in page["approvals"] if row["id"] == "oidc_approval")


page, row = oidc_approval("inbox_viewer")
assert row["can_decide"] is False, "an OIDC viewer is offered Approve"
refused = client.post("/approvals/oidc_approval/decision", json={"actor": "x", "decision": "APPROVED"})
assert refused.status_code == 403 and "Permission 'approve' is required" in refused.text, f"the OIDC viewer's decision answered {refused.status_code} {refused.text[:200]}"
assert oidc_approval("inbox_viewer")[0]["total"] == page["total"], "a refused decision lowered the count"
assert oidc_approval("inbox_editor")[1]["can_decide"] is False, "an OIDC editor is offered Approve"
assert oidc_approval("approvals_approver")[1]["can_decide"] is True, "an OIDC approver is refused Approve"
passed += 5
client.cookies.clear()

# The walkthrough through OIDC sessions (GOAL_HOME H12a): each step that runs says why it cannot be
# taken now, by the route's own two gates, and the server refuses what the step says it would.
def oidc_runs(session_id):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session_id)
    page = ok(client.get("/ui-state/walkthrough"), f"{session_id}'s walkthrough")
    return {step["id"]: step["reason"] for step in page["steps"] if step["run"]}


viewer_runs = oidc_runs("inbox_viewer")
assert viewer_runs == {"bootstrap": "Needs the edit permission.", "triage": "Needs the execute permission.", "report": "Needs the export permission."}, \
    f"an OIDC viewer is offered Start with sample data: {viewer_runs}"
refused = client.post("/scenarios/asset-reliability/run-triage", json={})
assert refused.status_code == 403 and "Permission 'execute' is required" in refused.text, f"the OIDC viewer's triage answered {refused.status_code} {refused.text[:200]}"
assert oidc_runs("inbox_editor")["bootstrap"] is None, "an OIDC editor is refused Start with sample data"
assert oidc_runs("approvals_approver")["triage"] == "Needs the execute permission.", "an OIDC approver is offered Run reliability triage"
passed += 4
client.cookies.clear()

# Favorites through OIDC sessions (GOAL_HOME H13a): kept for the principal, not the session, so a
# second browser of the same person sees them; a viewer may star (decision FI); another principal sees
# none of them, and no one signed out may star.
with SessionLocal() as db:
    now = int(time.time())
    for session_id in ("fav_a", "fav_b"):
        db.add(AuthSession(id=session_id, principal_id="fav@example.test", email="fav@example.test", display_name="Favorites",
                           roles=["viewer"], claims={"project_ids": ["default"]}, created_at=now, expires_at=now + 300, last_seen_at=now))
    db.commit()


def as_session(session_id):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session_id)


as_session("fav_a")
starred = client.put("/ui-state/favorites", json={"kind": "app", "id": "graph", "starred": True})
assert starred.status_code == 200, f"an OIDC viewer cannot star: {starred.status_code} {starred.text[:200]}"
as_session("fav_b")
assert [row["id"] for row in ok(client.get("/ui-state/favorites"), "fav_b's favorites")["favorites"]] == ["graph"],     "a second session of the same principal does not see its favorite"
as_session("inbox_viewer")
assert ok(client.get("/ui-state/favorites"), "inbox_viewer's favorites")["count"] == 0, "another principal sees fav's favorites"
client.cookies.clear()
anonymous = client.put("/ui-state/favorites", json={"kind": "app", "id": "map", "starred": True})
assert anonymous.status_code == 401, f"a signed-out star answered {anonymous.status_code}"
passed += 4
client.cookies.clear()

# The Account menu's two sign-outs (GOAL_HOME H10): one ends the session it is sent
# with, and all_sessions ends every session of that principal.
def seed_session(session_id):
    with SessionLocal() as db:
        now = int(time.time())
        db.add(AuthSession(
            id=session_id, principal_id="multi@example.test", email="multi@example.test",
            display_name="Two Tabs", roles=["viewer"], claims={},
            created_at=now, expires_at=now + 300, last_seen_at=now,
        ))
        db.commit()


def session_status(session_id):
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, session_id)
    return client.get("/auth/session").status_code


seed_session("multi_a")
seed_session("multi_b")
client.cookies.clear()
client.cookies.set(SESSION_COOKIE, "multi_a")
ended = ok(client.post("/auth/logout", json={"all_sessions": False}), "sign out of this session")
assert ended["ended"] == 1, f"sign out of this session reported {ended}"
assert session_status("multi_b") == 200, "signing out of one session ended the principal's other session"
assert session_status("multi_a") == 401, "sign out left its own session alive"
passed += 3
seed_session("multi_a")
client.cookies.clear()
client.cookies.set(SESSION_COOKIE, "multi_a")
ended = ok(client.post("/auth/logout", json={"all_sessions": True}), "sign out of all sessions")
assert ended["ended"] == 2, f"sign out of all sessions reported {ended}, not the principal's two"
assert session_status("multi_b") == 401, "all_sessions left the principal's other session alive"
assert session_status("multi_a") == 401, "all_sessions left its own session alive"
# A tab whose own session already ended carries none, so it can find none of the others.
client.cookies.clear()
ended = ok(client.post("/auth/logout", json={"all_sessions": True}), "sign out of all sessions with no session")
assert ended["ended"] == 0, f"all_sessions with no session reported {ended}"
passed += 4
os.environ["APP_ENV"] = "test"
os.environ["AUTH_MODE"] = "local"
client.cookies.clear()

# Sign-in with no next arrives where /workspace does, Home (GOAL_HOME H4, decision Z); a next off
# this site is refused for the same place, and one on it is kept: in local mode, where the login
# redirects at once, and through an OIDC flow, which stores where to go after the provider.
# "//host" and "/\host" start with "/" but browsers read both as another site, and a tab or
# newline is dropped before parsing, so "/<tab>/host" is "//host": all of them go Home.
from app import production_auth as auth_module  # noqa: E402
cases = (("/auth/login", "/workspace"), ("/auth/login?next=https://example.com/", "/workspace"),
         ("/auth/login?next=//evil.example", "/workspace"),
         ("/auth/login?next=/%5Cevil.example", "/workspace"),
         ("/auth/login?next=/%09/evil.example", "/workspace"),
         ("/auth/login?next=/%0A/evil.example", "/workspace"),
         ("/auth/login?next=/workspace/decision", "/workspace/decision"),
         ("/auth/login?next=/workspace/objects%3Ftab%3Dlinks", "/workspace/objects?tab=links"))
for asked, expected in cases:
    landed = client.get(asked, follow_redirects=False)
    assert landed.status_code in (302, 307) and landed.headers["location"] == expected, \
        f"{asked} sent sign-in to {landed.headers.get('location')!r}, not {expected!r}"
    passed += 1
discovery, client_id = auth_module._discovery, os.environ.get("OIDC_CLIENT_ID")
auth_module._discovery = lambda: {"authorization_endpoint": "https://idp.example.test/authorize"}
os.environ["AUTH_MODE"] = "oidc"
os.environ["OIDC_CLIENT_ID"] = "home-test"
try:
    for asked, expected in cases:
        client.cookies.clear()
        started = client.get(asked, follow_redirects=False)
        assert started.status_code in (302, 307) and started.headers["location"].startswith("https://idp.example.test/authorize?"), \
            f"{asked} in OIDC mode did not go to the provider: {started.status_code} {started.headers.get('location')!r}"
        with SessionLocal() as db:
            flow = db.get(auth_module.OidcFlow, started.cookies.get(auth_module.FLOW_COOKIE))
            assert flow is not None and flow.next_path == expected, \
                f"{asked} in OIDC mode will arrive at {getattr(flow, 'next_path', None)!r}, not {expected!r}"
        passed += 1
finally:
    auth_module._discovery = discovery
    os.environ["AUTH_MODE"] = "local"
    if client_id is None:
        os.environ.pop("OIDC_CLIENT_ID", None)
    else:
        os.environ["OIDC_CLIENT_ID"] = client_id
    client.cookies.clear()

print(f"\nPlatform runtime verified: {passed} assertions passed.")
from app.database import engine as _engine  # noqa: E402
_engine.dispose()
tmpdir.cleanup()
