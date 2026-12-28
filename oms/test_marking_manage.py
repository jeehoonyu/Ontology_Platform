"""Who may grant on a marking (R15 of GOAL_REPAIR_2026-08-23).

Owner's decision, 2026-12-25: only a holder of `manage` on a marking may grant or revoke
permissions on it, and whoever creates a marking holds `manage` on it. The `administer`
tier is still required too. Markings created before this have no manager; a platform-wide
administrator may name their first one, once.

Builds a local FastAPI app from the security routers only. Run from oms/:
    python test_marking_manage.py
"""

import os
import tempfile

_t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_t.name, 't.db')}"

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import Base, engine, SessionLocal
from app import models, models_action, production_auth  # noqa: F401
from app import security_data as SD
from app import security_propagation as SP

Base.metadata.create_all(bind=engine)

api = FastAPI()
api.include_router(SD.router)
api.include_router(SP.router)
client = TestClient(api)

passed = 0


def check(cond, label):
    global passed
    assert cond, f"FAILED: {label}"
    passed += 1
    print(f"  ok: {label}")


def as_caller(principal_id, permissions=("*",), project_ids=()):
    """Requests after this run as `principal_id`. An administrator by default; a
    platform-wide one only when `project_ids` includes "*"."""
    roles = ["administrator"] if "*" in permissions else ["viewer"]
    caller = production_auth.Principal(principal_id, principal_id, None, roles, list(permissions),
                                       project_ids=list(project_ids))
    api.dependency_overrides[production_auth.current_principal] = lambda: caller


def holds(principal, marking_id, permission):
    db = SessionLocal()
    try:
        return SD.principal_has_marking_permission(db, principal, marking_id, permission)
    finally:
        db.close()


def audits(event_type, actor=None):
    db = SessionLocal()
    try:
        q = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == event_type)
        if actor is not None:
            q = q.filter(models_action.AuditLog.actor == actor)
        return q.all()
    finally:
        db.close()


def grant_count(marking_id):
    db = SessionLocal()
    try:
        return db.query(SD.MarkingGrant).filter(SD.MarkingGrant.marking_id == marking_id).count()
    finally:
        db.close()


print("== The creator of a marking manages it ==")
as_caller("alice")
r = client.post("/markings", json={"id": "m1", "display_name": "Secret", "category": "SECRET"})
check(r.status_code == 200, "alice creates m1 -> 200")
grants = client.get("/markings/m1/grants").json()
check([(g["principal"], g["permission"]) for g in grants] == [("alice", "manage")],
      f"m1's only grant is alice's manage: {grants}")
check(holds("alice", "m1", "manage"), "alice holds manage on m1")
check(not holds("alice", "m1", "remove"), "manage alone is not REMOVE")
created = audits("security.marking.created", actor="alice")
check(len(created) == 1 and created[0].subject_id == "m1" and created[0].payload["manager"] == "alice",
      "creation is audited with alice as actor and manager")

print("== An administrator without manage cannot grant, even to themselves ==")
as_caller("mallory")
before = grant_count("m1")
r = client.post("/markings/m1/grant-permission", json={"principal": "mallory", "permission": "remove"})
check(r.status_code == 403, f"mallory grants herself REMOVE -> 403 ({r.status_code})")
r = client.post("/markings/m1/grant", json={"principal": "mallory"})
check(r.status_code == 403, "mallory grants herself a full grant -> 403")
r = client.post("/markings/m1/grant-permission", json={"principal": "mallory", "permission": "manage"})
check(r.status_code == 403, "mallory grants herself manage -> 403")
check(grant_count("m1") == before and not holds("mallory", "m1", "remove"), "no grant row was written")
check(not audits("security.marking.permission_granted", actor="mallory")
      and not audits("security.marking.granted", actor="mallory"), "nothing audited for the refused grants")

print("== A category Admin role confers no manage ==")
as_caller("alice")
r = client.post("/marking-categories", json={"id": "SECRET", "name": "Secret"})
check(r.status_code == 200, "category SECRET created")
r = client.post("/marking-categories/SECRET/roles", json={"principal": "mallory", "role": "admin"})
check(r.status_code == 200, "mallory is made category Admin")
as_caller("mallory")
r = client.post("/markings/m1/grant-permission", json={"principal": "mallory", "permission": "remove"})
check(r.status_code == 403, "category Admin still cannot grant on m1 -> 403")

print("== With manage the grant works, audited as the manager ==")
as_caller("alice")
r = client.post("/markings/m1/grant-permission", json={"principal": "mallory", "permission": "remove"})
check(r.status_code == 200 and r.json()["permission"] == "remove", "alice grants mallory REMOVE -> 200")
mallory_remove = r.json()["id"]
check(holds("mallory", "m1", "remove"), "mallory now holds REMOVE")
check(any(a.subject_id == mallory_remove for a in audits("security.marking.permission_granted", actor="alice")),
      "the grant is audited with alice as actor")
r = client.post("/markings/m1/grant-permission", json={"principal": "bob", "permission": "manage"})
check(r.status_code == 200, "alice makes bob a manager")
bob_manage = r.json()["id"]
as_caller("bob")
r = client.post("/markings/m1/grant-permission", json={"principal": "carol", "permission": "apply"})
check(r.status_code == 200, "bob, a manager, grants carol APPLY")
r = client.post("/markings/m1/grant", json={"principal": "dave"})
check(r.status_code == 200 and r.json()["permission"] == "*", "bob issues a legacy full grant to dave")
as_caller("dave")
r = client.post("/markings/m1/grant-permission", json={"principal": "erin", "permission": "apply"})
check(r.status_code == 200, "a full grant satisfies manage, as it satisfies every permission")

print("== The administer tier is still required ==")
as_caller("bob", permissions=("view",))
r = client.post("/markings/m1/grant-permission", json={"principal": "frank", "permission": "apply"})
check(r.status_code == 403, "a manager without administer -> 403")
r = client.post("/markings", json={"id": "m-viewer", "display_name": "X", "category": "X"})
check(r.status_code == 403, "creating a marking needs administer")

print("== Revoking needs manage too ==")
as_caller("mallory")
r = client.delete(f"/markings/m1/grants/{bob_manage}")
check(r.status_code == 403, "mallory (REMOVE, no manage) revokes bob's manage -> 403")
check(holds("bob", "m1", "manage"), "bob is still a manager")
as_caller("alice")
r = client.delete(f"/markings/m1/grants/{mallory_remove}")
check(r.status_code == 200 and r.json()["revoked"] == mallory_remove, "alice revokes mallory's REMOVE -> 200")
check(not holds("mallory", "m1", "remove"), "mallory no longer holds REMOVE")
revoked = audits("security.marking.grant_revoked", actor="alice")
check(len(revoked) == 1 and revoked[0].payload["principal"] == "mallory"
      and revoked[0].payload["permission"] == "remove", "the revoke is audited with alice, naming what went")
r = client.delete("/markings/m1/grants/nope")
check(r.status_code == 404, "revoking an unknown grant -> 404")
r = client.delete(f"/markings/missing/grants/{bob_manage}")
check(r.status_code == 404, "revoking on an unknown marking -> 404")

print("== The last manager grant cannot be revoked ==")
dave_full = next(g["id"] for g in client.get("/markings/m1/grants").json() if g["principal"] == "dave")
check(client.delete(f"/markings/m1/grants/{bob_manage}").status_code == 200, "alice revokes bob's manage")
check(client.delete(f"/markings/m1/grants/{dave_full}").status_code == 200, "alice revokes dave's full grant")
alice_manage = next(g["id"] for g in client.get("/markings/m1/grants").json() if g["principal"] == "alice")
r = client.delete(f"/markings/m1/grants/{alice_manage}")
check(r.status_code == 409, "revoking the last manager -> 409")
check(holds("alice", "m1", "manage"), "alice still manages m1")

print("== Two managers revoking each other at once leave one (F1, PLAN_EVALS_ROUND_2026-12-28) ==")
db = SessionLocal()
try:
    db.add(SD.Marking(id="m-race", display_name="Race", category="PII", created_at=1))
    db.add(SD.MarkingGrant(id="g-race-alice", marking_id="m-race", principal="alice", permission="manage", created_at=1))
    db.add(SD.MarkingGrant(id="g-race-bob", marking_id="m-race", principal="bob", permission="manage", created_at=1))
    db.commit()
    stale = list(SD._manager_grants(db, "m-race"))
    db.expunge_all()
finally:
    db.close()
# Bob's request revoked alice and committed while alice's request was between its checks: alice's
# saw two managers and her own manage. Her revoke of bob must not leave the marking with none.
db = SessionLocal()
try:
    db.delete(db.get(SD.MarkingGrant, "g-race-alice"))
    db.commit()
finally:
    db.close()
real_grants, real_require = SD._manager_grants, SD._require_manage
SD._manager_grants = lambda _db, marking_id: stale if marking_id == "m-race" else real_grants(_db, marking_id)
SD._require_manage = lambda *_args: None
try:
    as_caller("alice")
    r = client.delete("/markings/m-race/grants/g-race-bob")
finally:
    SD._manager_grants, SD._require_manage = real_grants, real_require
check(r.status_code == 409, "the revoke that would leave no manager is refused after its delete is written -> 409")
check(holds("bob", "m-race", "manage"), "bob still manages m-race")
check(not [a for a in audits("security.marking.grant_revoked") if a.subject_id == "g-race-bob"],
      "the refused revoke left no audit row behind")

print("== Upgrade path: an old marking with no manager ==")
db = SessionLocal()
try:
    db.add(SD.Marking(id="m-old", display_name="Old", category="PII", created_at=1))
    db.add(SD.Marking(id="m-legacy", display_name="Legacy", category="PII", created_at=1))
    db.add(SD.MarkingGrant(id="g-legacy", marking_id="m-legacy", principal="lee", permission="*", created_at=1))
    db.commit()
finally:
    db.close()
as_caller("alice")
r = client.post("/markings/m-old/grant-permission", json={"principal": "alice", "permission": "remove"})
check(r.status_code == 403, "nobody manages an old marking, so no administrator can grant on it")
r = client.post("/markings/m-old/bootstrap-manager", json={"principal": "olga"})
check(r.status_code == 403, "an administrator of some projects only cannot bootstrap -> 403")
as_caller("root", project_ids=("*",))
r = client.post("/markings/m-old/bootstrap-manager", json={"principal": "olga"})
check(r.status_code == 200 and r.json()["principal"] == "olga" and r.json()["permission"] == "manage",
      "a platform-wide administrator names olga as first manager -> 200")
boot = audits("security.marking.manager_bootstrapped", actor="root")
check(len(boot) == 1 and boot[0].payload == {"marking_id": "m-old", "principal": "olga", "permission": "manage"},
      "the bootstrap is audited with root as actor and olga as manager")
r = client.post("/markings/m-old/bootstrap-manager", json={})
check(r.status_code == 409, "a second bootstrap -> 409")
check(not holds("root", "m-old", "manage"), "root did not take manage")
r = client.post("/markings/m1/bootstrap-manager", json={})
check(r.status_code == 409, "bootstrapping a marking its creator manages -> 409")
r = client.post("/markings/m-legacy/bootstrap-manager", json={})
check(r.status_code == 409, "a legacy full grant counts as a manager -> 409")
r = client.post("/markings/missing/bootstrap-manager", json={})
check(r.status_code == 404, "bootstrapping an unknown marking -> 404")
check(len(audits("security.marking.manager_bootstrapped")) == 1, "only the one bootstrap was audited")
as_caller("olga")
r = client.post("/markings/m-old/grant-permission", json={"principal": "pat", "permission": "apply"})
check(r.status_code == 200, "olga, now its manager, grants on m-old")
as_caller("root", project_ids=("*",))
r = client.post("/markings/m-old/grant-permission", json={"principal": "root", "permission": "remove"})
check(r.status_code == 403, "even a platform-wide administrator needs manage to grant")

print(f"\n{passed} assertions passed")
