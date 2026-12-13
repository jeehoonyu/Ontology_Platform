"""A route's audit entry names the caller who made the change, not "system".

Fourteen route handlers wrote their audit entry with `actor="system"` although a caller
was making the request: granting a marking-category role, creating a marking category,
rotating a cipher channel's keys, sweeping retention policies, creating schedules, media
sets, traces and metrics, and creating or authorizing webhooks, outbound apps, credentials
and listeners. The audit trail then said nobody in particular granted a role or rotated a
key. `audit_caller_actor` gates the opposite mistake (a name the caller typed); this gates
the constant. A background job or an inbound delivery has no caller of ours and may still
say "system", but not inside a route handler.

Run from the repository root:  python oms/test_route_audit_actor.py
"""
import ast
import os
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'route_actor.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models_action, production_auth  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0
APP_DIR = Path(__file__).resolve().parent / "app"
ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def _is_route(fn):
    return any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE_METHODS
               for d in fn.decorator_list)


def system_actors():
    found = []
    for path in sorted(APP_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not _is_route(fn):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    if keyword.arg == "actor" and isinstance(keyword.value, ast.Constant) \
                            and keyword.value.value == "system":
                        found.append(f"{path.name}:{node.lineno} {fn.name}")
    return found


# The static gate: no route handler writes the constant.
found = system_actors()
check(found == [], "no route handler records 'system' as the actor of its own change", found)

# The scan must actually see a route that does: a decoy proves it is not vacuous.
decoy = ast.parse('@router.post("/x")\ndef handler(db):\n    db.add(Log(actor="system"))\n')
check(_is_route(decoy.body[0]), "the scan recognises a route handler", None)
check(any(k.arg == "actor" and k.value.value == "system"
          for n in ast.walk(decoy) if isinstance(n, ast.Call) for k in n.keywords),
      "and the constant inside it", None)


def last_actor(event_type, subject_id):
    from app.database import SessionLocal
    with SessionLocal() as db:
        row = (db.query(models_action.AuditLog)
               .filter(models_action.AuditLog.event_type == event_type,
                       models_action.AuditLog.subject_id == subject_id)
               .one())
        return row.actor


ADMIN = production_auth.Principal("security-admin", "Security Admin", None, ["administrator"],
                                  ["view", "edit", "execute", "approve", "deploy", "administer"])
app.dependency_overrides[production_auth.current_principal] = lambda: ADMIN
try:
    ok(client.post("/marking-categories", json={"id": "pii-cat", "name": "PII"}), "create a marking category")
    check(last_actor("security.marking_category.created", "pii-cat") == "security-admin",
          "the category's creation names the admin", None)
    ok(client.post("/marking-categories/pii-cat/roles", json={"principal": "analyst", "role": "viewer"}),
       "grant a category role")
    check(last_actor("security.marking_category.role_granted", "pii-cat") == "security-admin",
          "the role grant names who granted it", None)

    ok(client.post("/cipher/channels", json={"id": "vault", "display_name": "Vault", "mode": "tokenize",
                                             "key_ref": "k1"}), "create a cipher channel")
    ok(client.post("/cipher/channels/vault/rotate"), "rotate the channel's keys")
    check(last_actor("cipher.key.rotated", "vault") == "security-admin", "the key rotation names who rotated", None)

    ok(client.post("/observability/traces", json={"id": "trace-1", "workflow": "ingest"}), "record a trace")
    check(last_actor("observability.trace.created", "trace-1") == "security-admin",
          "the trace names who recorded it", None)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"Route audit actor verified: {passed} checks.")
