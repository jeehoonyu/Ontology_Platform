"""`validate-primary-key` answers only what the caller may see.

`POST /ontology/object-types/{id}/validate-primary-key` reports whether a primary-key
value is taken and names the objects that hold it. A caller with plain `view` could ask
about a primary key marked sensitive, value by value, and learn which values exist and
which objects hold them, though every read of that property shows them `***`. The check
now refuses a masked primary key to a caller without `view_sensitive`. It also scans
every project, as a uniqueness check must, but named the ids of objects in projects the
caller cannot reach; those are now counted, not named.

Run from the repository root:  python oms/test_primary_key_probe.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'primary_key_probe.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, ontology_core, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def call(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("pk-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="pk-org", project_ids=["*"])
ANALYST = production_auth.Principal("pk-analyst", "Analyst", None, ["operator"], ["view"],
                                    organization_id="pk-org", project_ids=["alpha"])
CLEARED = production_auth.Principal("pk-cleared", "Cleared", None, ["operator"], ["view", "view_sensitive"],
                                    organization_id="pk-org", project_ids=["alpha"])

use(ADMIN)
call(client.post("/tenancy/organizations", json={"id": "pk-org", "display_name": "PK Org"}), "organization", 201)
for project in ("alpha", "beta"):
    call(client.post("/tenancy/projects", json={"id": project, "organization_id": "pk-org", "display_name": project}),
         f"project {project}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"ssn": {"type": "string", "sensitive": True}, "name": {"type": "string"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="ticket", project_id="alpha", display_name="Ticket", description="",
                             properties={"code": {"type": "string"}, "owner": {"type": "string"}},
                             created_at=1, updated_at=1))
    db.add(ontology_core.ObjectTypeProfile(object_type_id="person", api_name="person", primary_key="ssn",
                                           title_key="name", properties={}, created_at=1, updated_at=1))
    db.add(ontology_core.ObjectTypeProfile(object_type_id="ticket", api_name="ticket", primary_key="code",
                                           title_key="code", properties={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"ssn": "111-22-3333", "name": "Ada"}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="t1", project_id="alpha", object_type_id="ticket",
                                 properties={"code": "T-1", "owner": "ada"}, created_at=1, updated_at=1))
    # A stray of the same type in a project the analyst cannot reach, holding the same code.
    db.add(models.ObjectInstance(id="t-beta", project_id="beta", object_type_id="ticket",
                                 properties={"code": "T-1", "owner": "bob"}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="t-beta-2", project_id="beta", object_type_id="ticket",
                                 properties={"code": "T-9", "owner": "bob"}, created_at=1, updated_at=1))
    db.commit()


def probe(object_type_id, properties):
    return client.post(f"/ontology/object-types/{object_type_id}/validate-primary-key",
                       json={"properties": properties})


use(ANALYST)
denied = call(probe("person", {"ssn": "111-22-3333"}), "a masked primary key is refused to the analyst", 403)
check(denied["detail"]["fields"] == ["ssn"], "the refusal names the masked key", denied)
check("p1" not in str(denied), "the refusal names no object", denied)
call(probe("person", {"ssn": "000-00-0000"}), "an untaken value is refused the same way", 403)

seen = call(probe("ticket", {"code": "T-1"}), "a plain primary key is still checked")
check(seen["duplicate"] is True and seen["unique"] is False, "a taken code is reported taken", seen)
check(seen["conflicting_object_ids"] == ["t1"], "only the analyst's own object is named", seen)
check(seen["conflicts_in_other_projects"] == 1, "the beta object is counted, not named", seen)

seen = call(probe("ticket", {"code": "T-9"}), "a code taken only in beta")
check(seen["duplicate"] is True, "a code taken elsewhere is still not unique", seen)
check(seen["conflicting_object_ids"] == [], "but no beta id is named", seen)
check(seen["conflicts_in_other_projects"] == 1, "it is counted", seen)

seen = call(probe("ticket", {"code": "T-404"}), "a free code")
check(seen["unique"] is True and seen["conflicts_in_other_projects"] == 0, "a free code is unique", seen)

use(CLEARED)
seen = call(probe("person", {"ssn": "111-22-3333"}), "a cleared reader may check the masked key")
check(seen["conflicting_object_ids"] == ["p1"], "and sees which object holds it", seen)

use(ADMIN)
seen = call(probe("ticket", {"code": "T-1"}), "an admin reaches every project")
check(sorted(seen["conflicting_object_ids"]) == ["t-beta", "t1"], "so both holders are named", seen)
check(seen["conflicts_in_other_projects"] == 0, "and none is hidden", seen)

app.dependency_overrides.clear()
print(f"primary key probe: {passed} checks passed")
