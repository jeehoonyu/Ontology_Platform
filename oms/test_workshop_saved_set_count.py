"""A Workshop saved-object-set widget counts the objects its set admits.

`GET /apps/workshop/{id}/render` resolved a `saved_object_set` widget with a count of
every object of the set's type in the module's project, ignoring the set's filters, so a
set of three open cases in a type of a hundred showed 100. The count now applies the
set's filters, as `/object-sets/saved/{id}/objects` does. A set that filters on a
property the reader may not see would answer that property by its count, so for a
reader without `view_sensitive` such a set shows no count and names the masked field.

Run from the repository root:  python oms/test_workshop_saved_set_count.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'workshop_saved_set_count.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import apps, models, production_auth  # noqa: E402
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


ADMIN = production_auth.Principal("ws-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="ws-org", project_ids=["*"])
ANALYST = production_auth.Principal("ws-analyst", "Analyst", None, ["operator"], ["view"],
                                    organization_id="ws-org", project_ids=["alpha"])
CLEARED = production_auth.Principal("ws-cleared", "Cleared", None, ["operator"], ["view", "view_sensitive"],
                                    organization_id="ws-org", project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": "ws-org", "display_name": "Workshop Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ws-org", "display_name": project}),
       f"project {project}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="case", project_id="alpha", display_name="Case", description="",
                             properties={"status": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for index in range(10):
        db.add(models.ObjectInstance(id=f"c{index}", project_id="alpha", object_type_id="case",
                                     properties={"status": "OPEN" if index < 3 else "CLOSED",
                                                 "salary": 100000 if index < 2 else 50000},
                                     created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="stray", project_id="beta", object_type_id="case",
                                 properties={"status": "OPEN", "salary": 100000}, created_at=1, updated_at=1))
    db.add(models.SavedObjectSet(id="open_cases", project_id="alpha", display_name="Open cases",
                                 object_type_id="case", filters={"status": "OPEN"}, created_at=1, updated_at=1))
    db.add(models.SavedObjectSet(id="high_pay", project_id="alpha", display_name="High pay",
                                 object_type_id="case", filters={"salary": 100000}, created_at=1, updated_at=1))
    db.add(models.SavedObjectSet(id="all_cases", project_id="alpha", display_name="All cases",
                                 object_type_id="case", filters={}, created_at=1, updated_at=1))
    db.add(apps.WorkshopModule(id="console", project_id="alpha", display_name="Console", variables={}, layout={},
                               widgets=[{"type": "metric", "title": "Open", "saved_object_set_id": "open_cases"},
                                        {"type": "metric", "title": "High pay", "saved_object_set_id": "high_pay"},
                                        {"type": "metric", "title": "All", "saved_object_set_id": "all_cases"}],
                               created_at=1, updated_at=1))
    db.commit()


def counts():
    widgets = ok(client.get("/apps/workshop/console/render"), "the module renders")["widgets"]
    return {w["saved_object_set_id"]: w["resolved"] for w in widgets}


use(ANALYST)
seen = counts()
check(seen["open_cases"]["count"] == 3, "the open-cases set counts the three open cases, not the type", seen)
check(seen["all_cases"]["count"] == 10, "an unfiltered set counts the project's objects, not beta's", seen)
check(seen["high_pay"]["count"] is None, "a set filtering on a masked salary shows no count", seen)
check(seen["high_pay"]["masked_fields"] == ["salary"], "that set names the masked field", seen)
check(seen["open_cases"]["display_name"] == "Open cases", "the widget keeps the set's name", seen)

use(CLEARED)
seen = counts()
check(seen["high_pay"]["count"] == 2, "a cleared reader sees the high-pay count", seen)
check("masked_fields" not in seen["high_pay"], "a cleared reader sees no masked field", seen)
check(seen["open_cases"]["count"] == 3, "a cleared reader sees the same open count", seen)

app.dependency_overrides.clear()
print(f"workshop saved set count: {passed} checks passed")
