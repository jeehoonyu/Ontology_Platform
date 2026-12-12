"""Object views respect sensitive-property masking.

`GET /object-views/{type}/{object}/rendered` and the panel form factor returned every
property value of the object, sensitive ones included, to any caller who could see the
object: in the standard view, in property-list widgets and inside markdown templates. A tab
shown only when a sensitive property met a condition also told the caller something about
the hidden value, and the panel read an object of any type under this type's property names.
Each case below failed before the change.

Run from the repository root:  python oms/test_object_views_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_views_masking.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "ov-org", "display_name": "Views Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "ov-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="employee", project_id="alpha", display_name="Employee", description="",
                             properties={"name": {"type": "string"}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="asset", project_id="alpha", display_name="Asset", description="",
                             properties={"name": {"type": "string"}, "salary": {"type": "number"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="e1", project_id="alpha", object_type_id="employee",
                                 properties={"name": "Ana", "team": "red", "salary": 123456}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="a1", project_id="alpha", object_type_id="asset",
                                 properties={"name": "Pump", "salary": 777}, created_at=1, updated_at=1))
    db.commit()

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="ov-org", project_ids=["alpha"])


def as_analyst(call):
    app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
    try:
        return call()
    finally:
        app.dependency_overrides.pop(production_auth.current_principal, None)


def props_of(rendered):
    return [w["resolved"]["properties"] for t in rendered["tabs"] for w in t["widgets"]
            if w.get("widget_type") == "property_list"]


# Standard view (no configured view yet).
admin_std = ok(client.get("/object-views/employee/e1/rendered"), "the administrator renders the standard view")
check(props_of(admin_std)[0]["salary"] == 123456, "the administrator reads salary in the standard view", admin_std)
std = as_analyst(lambda: ok(client.get("/object-views/employee/e1/rendered"), "the analyst renders the standard view"))
check(props_of(std)[0] == {"name": "Ana", "team": "red", "salary": "***"}, "salary is masked in the standard view", std)

# Panel form factor.
panel = as_analyst(lambda: ok(client.get("/object-views/employee/form-factor/panel", params={"object_id": "e1"}),
                              "the analyst opens the panel"))
check(panel["property_values"]["salary"] == "***" and panel["property_values"]["name"] == "Ana",
      "salary is masked in the panel", panel)
admin_panel = ok(client.get("/object-views/employee/form-factor/panel", params={"object_id": "e1"}), "admin panel")
check(admin_panel["property_values"]["salary"] == 123456, "the administrator reads salary in the panel", admin_panel)
other = ok(client.get("/object-views/employee/form-factor/panel", params={"object_id": "a1"}),
           "the panel with another type's object")
check(other["property_values"] is None, "the panel does not read an asset as an employee", other)

# Configured view with widgets and conditional tabs.
view = ok(client.post("/object-views", json={"object_type_id": "employee"}), "create a view")["id"]
overview = ok(client.post(f"/object-views/view/{view}/tabs", json={"display_name": "Overview"}), "add overview tab")["id"]
ok(client.post(f"/object-views/view/{view}/tabs", json={
    "display_name": "High earners",
    "conditional_visibility": {"property_conditions": [{"property": "salary", "op": "gt", "value": 100000}]}}),
   "add a tab that depends on salary")
ok(client.post(f"/object-views/view/{view}/tabs", json={
    "display_name": "Red team",
    "conditional_visibility": {"property_conditions": [{"property": "team", "op": "eq", "value": "red"}]}}),
   "add a tab that depends on team")
ok(client.post(f"/object-views/tabs/{overview}/widgets", json={
    "widget_type": "property_list", "config": {"properties": ["name", "salary"]}}), "add a property list")
ok(client.post(f"/object-views/tabs/{overview}/widgets", json={
    "widget_type": "markdown", "config": {"template": "{{name}} earns {{salary}}"}}), "add a markdown widget")

admin = ok(client.get("/object-views/employee/e1/rendered"), "the administrator renders the view")
check([t["display_name"] for t in admin["tabs"]] == ["Overview", "High earners", "Red team"],
      "the administrator sees every tab", admin)
check(props_of(admin)[0]["salary"] == 123456, "the administrator reads salary in the widget", admin)
texts = [w["resolved"]["text"] for t in admin["tabs"] for w in t["widgets"] if w["widget_type"] == "markdown"]
check(texts == ["Ana earns 123456"], "the administrator's markdown shows salary", texts)

seen = as_analyst(lambda: ok(client.get("/object-views/employee/e1/rendered"), "the analyst renders the view"))
check([t["display_name"] for t in seen["tabs"]] == ["Overview", "Red team"],
      "a tab that depends on a masked field stays hidden", seen)
check(props_of(seen)[0] == {"name": "Ana", "salary": "***"}, "salary is masked in the widget", seen)
texts = [w["resolved"]["text"] for t in seen["tabs"] for w in t["widgets"] if w["widget_type"] == "markdown"]
check(texts == ["Ana earns ***"], "salary is masked in the markdown", texts)
check("123456" not in str(seen) and "123456" not in str(std) and "123456" not in str(panel),
      "the salary appears nowhere the analyst reads")

print(f"object views masking: {passed} checks passed")
