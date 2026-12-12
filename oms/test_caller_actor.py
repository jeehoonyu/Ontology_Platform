"""An audit entry names the signed-in caller, not a name typed into the request.

Suite home for `audit_caller_actor`, which `audit_check_coverage` requires.

Forty-five handlers accepted `actor`, `reviewer` or a similar field and recorded it as the
one who acted: who passed a data checkpoint, who reviewed an ontology proposal, who granted
a project role, who triggered a schedule. Under AUTH_MODE=oidc that name is whatever the
caller typed. `production_auth.acting_as` is now the one rule: the authenticated caller
under OIDC, the request's name (or the caller) in local mode, where there is one principal.

This holds the rule itself, the census's three readings of a use (written, checked,
resolved), the census at zero, and the effect end to end: a bearer token's holder who
names someone else still lands in the checkpoint record and the audit log as themselves.

  python oms/test_caller_actor.py
"""
import ast
import os
import sys
import tempfile
import textwrap
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'caller_actor.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import audit_caller_actor  # noqa: E402
from app import models_action, production_auth, security_data  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# --- the rule ------------------------------------------------------------------
caller = production_auth.Principal("token-holder", "Holder", None, ["operator"], ["view"], project_ids=["alpha"])
check(production_auth.acting_as(caller, "someone-else") == "someone-else", "local mode keeps a name the request gives")
check(production_auth.acting_as(caller, None) == "token-holder", "and falls back to the caller when it gives none")
os.environ["AUTH_MODE"] = "oidc"
try:
    check(production_auth.acting_as(caller, "someone-else") == "token-holder", "under OIDC the caller wins over a typed name")
    check(production_auth.acting_as(caller, None) == "token-holder", "and stands in when no name is given")
finally:
    os.environ["AUTH_MODE"] = "local"


# --- the census's three readings -----------------------------------------------
def uses(source, field):
    function = ast.parse(textwrap.dedent(source)).body[0]
    return audit_caller_actor._uses(function, field)


body_actor = {"kind": "body", "field": "actor", "body": "body"}
query_actor = {"kind": "query", "field": "actor", "body": None}
check(uses('''
def handler(body, principal):
    """Docstring naming body.actor is not a use."""
    audit(actor=body.actor)
''', body_actor) == {"written": 1, "refused": 0, "resolved": 0}, "a name written into an audit is counted")
check(uses('''
def handler(body, principal):
    if body.actor is not None and body.actor != principal.id:
        raise Forbidden(f"may not name {body.actor}")
    if body.actor and not can_manage(body.actor):
        raise Forbidden("no")
''', body_actor)["written"] == 0, "a comparison, a condition and an error message are checks, not attribution")
check(uses('''
def handler(actor, principal):
    actor = production_auth.acting_as(principal, actor)
    audit(actor=actor)
''', query_actor)["resolved"] == 1, "a name passed through acting_as is resolved")
check(uses('''
def handler(body, principal):
    audit(actor=principal.id)
''', body_actor) == {"written": 0, "refused": 0, "resolved": 0}, "a field the handler never reads costs nothing")

# --- the census -----------------------------------------------------------------
reading = audit_caller_actor.read()
check(reading["handlers"] > 50, "the census sees the mutating handlers that accept such a name", reading["handlers"])
check(reading["findings"] == [], "every handler that records the name resolves it through the caller", reading["findings"])
check(reading["stale_exemptions"] == [], "no exemption outlives its handler", reading["stale_exemptions"])

# --- end to end: a checkpoint passed with a bearer token ----------------------------
created = client.post("/admin/service-accounts", json={"id": "ckpt-bot", "display_name": "Checkpoint bot",
                                                       "organization_id": "local"})
check(created.status_code == 201, "service account", created.text[:300])
issued = client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "ckpt-bot",
                                            "scopes": ["view", "edit", "administer"]})
check(issued.status_code == 201, "token", issued.text[:300])
secret = issued.json()["token"]

for checkpoint_id in ("ckpt_local", "ckpt_oidc"):
    response = client.post("/checkpoints", json={"id": checkpoint_id, "action_label": "Export rows"})
    check(response.status_code == 200, f"create {checkpoint_id}", response.text[:300])

response = client.post("/checkpoints/ckpt_local/pass", json={"justification": "demo", "actor": "demo-operator"})
check(response.status_code == 200 and response.json().get("passed_by") == "demo-operator",
      "in local mode a demo may say who it passes a checkpoint for", response.text[:300])

os.environ["AUTH_MODE"] = "oidc"
try:
    response = client.post("/checkpoints/ckpt_oidc/pass", json={"justification": "quarterly export", "actor": "the-ceo"},
                           headers={"Authorization": f"Bearer {secret}"})
finally:
    os.environ["AUTH_MODE"] = "local"
check(response.status_code == 200, "the token holder passes the checkpoint", response.text[:300])
check(response.json().get("passed_by") == "ckpt-bot", "under OIDC the record names the token holder, not the typed name",
      response.json())
with SessionLocal() as db:
    row = db.get(security_data.Checkpoint, "ckpt_oidc")
    check(row.passed_by == "ckpt-bot", "the stored checkpoint record agrees", row.passed_by)
    audits = [entry.actor for entry in db.query(models_action.AuditLog)
              .filter(models_action.AuditLog.event_type == "security.checkpoint.passed",
                      models_action.AuditLog.subject_id == "ckpt_oidc").all()]
    check(audits == ["ckpt-bot"], "and so does the audit log", audits)

print(f"Caller-named actors verified: {passed} checks.")
