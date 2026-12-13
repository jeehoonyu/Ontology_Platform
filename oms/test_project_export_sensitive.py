"""Exporting a project that holds sensitive values needs the permission that shows them.

`GET /project/export` returns a restorable snapshot: every object with every property
value as stored, and every change event with its before and after state. The operator
role holds `export` but not `view_sensitive`, so an operator downloaded in one call the
salaries and names that every object route masks for them. A snapshot cannot mask and
still restore, so the export is now refused with 403 for a caller without
`view_sensitive` when the project has a sensitive property, and runs as before for a
cleared caller or for a project with none.

Run from the repository root:  python oms/test_project_export_sensitive.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'project_export_sensitive.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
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
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("ex-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="ex-org", project_ids=["*"])
OPERATOR = production_auth.Principal("ex-operator", "Operator", None, ["operator"],
                                     ["view", "edit", "execute", "export"],
                                     organization_id="ex-org", project_ids=["alpha", "beta"])
CLEARED = production_auth.Principal("ex-cleared", "Cleared", None, ["operator"],
                                    ["view", "edit", "execute", "export", "view_sensitive"],
                                    organization_id="ex-org", project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": "ex-org", "display_name": "Export Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ex-org", "display_name": project}),
       f"project {project}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string", "sensitive": True}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"name": "Ana Secret", "team": "ops", "salary": 123456},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectType(id="site", project_id="beta", display_name="Site", description="",
                             properties={"city": {"type": "string"}}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="s1", project_id="beta", object_type_id="site",
                                 properties={"city": "Lisbon"}, created_at=1, updated_at=1))
    db.commit()

use(OPERATOR)
refused = ok(client.get("/project/export", params={"project_id": "alpha"}),
             "an operator without view_sensitive cannot export a project with sensitive properties", 403)
check("Ana Secret" not in str(refused) and "123456" not in str(refused), "the refusal holds no value", refused)
check(refused["detail"]["fields"] == ["person.name", "person.salary"], "the refusal names the masked fields", refused)
check("view_sensitive" in refused["detail"]["message"], "the refusal names the missing permission", refused)

plain = ok(client.get("/project/export", params={"project_id": "beta"}),
           "the same operator exports a project with no sensitive property")
check(any(row.get("id") == "s1" for row in plain.get("object_instances") or plain.get("objects") or []),
      "that export carries the project's objects", list(plain)[:40])

use(CLEARED)
full = ok(client.get("/project/export", params={"project_id": "alpha"}),
          "a caller with view_sensitive exports the project")
check("Ana Secret" in str(full) and "123456" in str(full), "the cleared export keeps the stored values")

use(ADMIN)
ok(client.get("/project/export", params={"project_id": "alpha"}), "an administrator exports the project")

app.dependency_overrides.clear()
print(f"project export sensitive: {passed} checks passed")
