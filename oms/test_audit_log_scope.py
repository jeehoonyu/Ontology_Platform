"""The audit log keeps to the caller's projects.

`GET /audit-logs`, `/audit-logs/search` and `/audit-logs/action-log` listed every
audit row to any caller who could view anything. An action's parameters and an
approval's inputs travel in those rows, so an analyst in one project could read
what was done in another. Each row is now placed by the project its payload
names: a project's rows go to whoever may view that project, and rows naming no
project (sign-ins, role grants, user changes) go to administrators only.
`/audit-logs` also refuses a limit outside 1 to 1000. Each case below failed
before the change.

Run from the repository root:  python oms/test_audit_log_scope.py
"""
import os
import tempfile
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'audit_log_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models_action, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "al-org", "display_name": "Audit Org"}), "create organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "al-org", "display_name": project}),
       f"create project {project}", 201)

SEEDED = [
    ("action.executed", "action_type", "alpha-act", {"project_id": "alpha", "parameters": {"note": "alpha detail"}}),
    ("action.executed", "action_type", "beta-act", {"project_id": "beta", "parameters": {"note": "beta secret"}}),
    ("action.approval.requested", "approval_request", "beta-approval", {"project": "beta", "parameters": {"amount": 9}}),
    ("security.role.granted", "role", "platform-role", {"role": "admin"}),
    ("admin.user.disabled", "user", "platform-user", None),
]
with SessionLocal() as db:
    for index, (event_type, subject_type, subject_id, payload) in enumerate(SEEDED):
        db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor="seed", event_type=event_type,
                                      subject_type=subject_type, subject_id=subject_id, payload=payload,
                                      created_at=10_000_000_000 + index))
    db.commit()

MINE = {subject_id for _, _, subject_id, _ in SEEDED}


def subjects(rows):
    return {row["subject_id"] for row in rows} & MINE


def search(path):
    return subjects(ok(client.get(path), f"read {path}")["results"])


plain = subjects(ok(client.get("/audit-logs?limit=1000"), "the administrator reads /audit-logs"))
check(plain == MINE, "the administrator reads every row", plain)
check(search("/audit-logs/search?limit=1000") == MINE, "the administrator searches every row")
check(search("/audit-logs/action-log?limit=1000") == {"alpha-act", "beta-act", "beta-approval"},
      "the administrator's action log covers both projects")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                    organization_id="al-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    response = client.get("/audit-logs?limit=1000")
    rows = ok(response, "the analyst reads /audit-logs")
    check(subjects(rows) == {"alpha-act"}, "the analyst reads alpha's row only", subjects(rows))
    check("beta secret" not in response.text, "beta's parameters never appear", response.text[:300])
    check(search("/audit-logs/search?limit=1000") == {"alpha-act"}, "search keeps to alpha")
    check(search("/audit-logs/search?event_type=action.executed") == {"alpha-act"}, "a filtered search keeps to alpha")
    check(search("/audit-logs/search?category=security") == set(), "platform security rows stay hidden")
    check(search("/audit-logs/action-log?limit=1000") == {"alpha-act"}, "the action log keeps to alpha")
    limited = ok(client.get("/audit-logs/search?limit=1&event_type=action.executed"), "a limit of one")
    check([row["subject_id"] for row in limited["results"]] == ["alpha-act"],
          "a limit counts only readable rows", limited)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

BETA = production_auth.Principal("beta-viewer", "Beta viewer", None, ["viewer"], ["view"],
                                 organization_id="al-org", project_ids=["beta"])
app.dependency_overrides[production_auth.current_principal] = lambda: BETA
try:
    check(search("/audit-logs/search?limit=1000") == {"beta-act", "beta-approval"},
          "a beta viewer reads beta's rows, including one that names its project as `project`")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

ok(client.get("/audit-logs?limit=0"), "a limit of 0 is refused", 422)
ok(client.get("/audit-logs?limit=-1"), "a negative limit is refused", 422)
ok(client.get("/audit-logs?limit=1000000"), "a limit over 1000 is refused", 422)
check(len(ok(client.get("/audit-logs?limit=2"), "a limit of 2")) == 2, "a limit of 2 returns two rows")

print(f"audit log scope verified: {passed} checks passed")
