"""Interfaces span projects; reading one does not name another project's object types.

An interface and a shared property type are shared by every project, by design, so the rows
that implement or consume them belong to many projects. Several reads returned all of those
rows to anyone who could name the interface: which object types implement it and how their
properties map, which object types inherit a shared property, whether another project's
property was locked. Each of those reads now shows only object types the caller can read,
and the changes to these shared definitions record who made them.

Run from the repository root:  python oms/test_interface_cross_project_reads.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'iface_reads.db')}"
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


def use(principal):
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


def actor_of(event_type, subject_id):
    with SessionLocal() as db:
        rows = (db.query(models_action.AuditLog.actor)
                .filter(models_action.AuditLog.event_type == event_type,
                        models_action.AuditLog.subject_id == subject_id).all())
        return {row.actor for row in rows}


ok(client.post("/tenancy/organizations", json={"id": "if-org", "display_name": "Iface Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "if-org", "display_name": project_id}),
       f"project {project_id}", 201)

ok(client.post("/interfaces", json={"id": "trackable", "display_name": "Trackable",
                                    "properties": {"code": {"base_type": "string", "required": True}}}),
   "admin creates a shared interface")
ok(client.post("/shared-property-types", json={"id": "code_spt", "display_name": "Code", "base_type": "string"}),
   "admin creates a shared property type")
for project, object_type in (("alpha", "alpha_asset"), ("beta", "beta_asset")):
    ok(client.post("/object-types", json={"id": object_type, "project_id": project, "display_name": object_type,
                                          "properties": {"code": {"type": "string"}, "serial": {"type": "string"}}}),
       f"create {object_type}")
    ok(client.post(f"/object-types/{object_type}/implement-interface",
                   json={"interface_id": "trackable", "property_mappings": {"code": "code"}}),
       f"{object_type} implements trackable")
    ok(client.post("/shared-property-types/code_spt/apply", json={"object_type_id": object_type, "property_name": "code"}),
       f"{object_type}.code inherits the shared property")

ALPHA = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id="if-org", project_ids=["alpha"])

use(ALPHA)
try:
    listed = ok(client.get("/interfaces/trackable/implementations"), "alpha lists the interface's implementations")
    check({row["object_type_id"] for row in listed["implementations"]} == {"alpha_asset"},
          "only alpha's implementer is listed", listed)
    ok(client.get("/object-types/alpha_asset/implemented-interfaces"), "alpha reads its own type's interfaces")
    ok(client.get("/object-types/beta_asset/implemented-interfaces"), "but not beta's type's", 403)
    ok(client.get("/object-types/nowhere/implemented-interfaces"), "a missing type is a 404", 404)

    consumers = ok(client.get("/shared-property-types/code_spt/consumers"), "alpha lists the shared property's consumers")
    check({row["object_type_id"] for row in consumers} == {"alpha_asset"}, "only alpha's consumer is listed", consumers)

    locked = client.post("/shared-property-types/code_spt/detach", json={"object_type_id": "beta_asset", "property_name": "code"})
    unlocked = client.post("/shared-property-types/code_spt/detach", json={"object_type_id": "beta_asset", "property_name": "serial"})
    check(locked.status_code == unlocked.status_code == 403,
          "detaching on beta's type is refused the same way whether or not its property is locked",
          (locked.status_code, unlocked.status_code))

    ok(client.post("/interfaces/trackable/link-type-constraints",
                   json={"api_name": "owner", "target_kind": "object_type", "target_id": "beta_asset"}),
       "a link constraint cannot name beta's type", 403)
    made = ok(client.post("/interfaces/trackable/link-type-constraints",
                          json={"id": "owner_c", "api_name": "owner", "target_kind": "object_type", "target_id": "alpha_asset"}),
              "but can name alpha's")
    check(actor_of("interfaces.link_constraint.created", "owner_c") == {"alpha-editor"}, "the constraint records who added it")
    ok(client.delete("/interfaces/trackable/link-type-constraints/owner_c"), "alpha removes the constraint")
    check(actor_of("interfaces.link_constraint.deleted", "owner_c") == {"alpha-editor"}, "and the removal is recorded", made)

    ok(client.post("/interfaces", json={"id": "alpha_iface", "display_name": "Alpha iface"}), "alpha creates an interface")
    check(actor_of("ontology.interface.created", "alpha_iface") == {"alpha-editor"}, "the interface records who created it")
    ok(client.post("/shared-property-types", json={"id": "alpha_spt", "display_name": "A", "base_type": "string"}),
       "alpha creates a shared property type")
    check(actor_of("ontology.shared_property_type.created", "alpha_spt") == {"alpha-editor"}, "which records who created it")
    ok(client.post("/shared-property-types/code_spt/detach", json={"object_type_id": "alpha_asset", "property_name": "code"}),
       "alpha detaches its own property")
    check(actor_of("ontology.shared_property_type.detached", "code_spt") == {"alpha-editor"}, "and the detach records who did it")
finally:
    use(None)

everything = ok(client.get("/interfaces/trackable/implementations"), "the administrator lists every implementation")
check({row["object_type_id"] for row in everything["implementations"]} == {"alpha_asset", "beta_asset"},
      "an every-project principal still sees both", everything)

print(f"Interface cross-project reads verified: {passed} checks.")
