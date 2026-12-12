"""Automate conditions respect sensitive-property masking.

An automation condition could filter on, or compare, a sensitive property. Whether such a
condition fires tells its author or whoever runs it the hidden value (does any employee
have `salary == 123456`?), so a caller without `view_sensitive` could learn it without
reading it. Such a caller may now neither add that condition, nor add a dependency whose
extra condition does, nor run an automation that holds one. Each case below failed before
the change.

Run from the repository root:  python oms/test_automate_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'automate_masking.db')}"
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


def refused(response, label, field="salary"):
    check(response.status_code == 403 and response.json()["detail"]["fields"] == [field], label, response.text)


ok(client.post("/tenancy/organizations", json={"id": "am-org", "display_name": "Automate Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "am-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="employee", project_id="alpha", display_name="Employee", description="",
                             properties={"name": {"type": "string"}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for i, (name, team, salary) in enumerate([("Ana", "red", 123456), ("Bo", "blue", 98765)], start=1):
        db.add(models.ObjectInstance(id=f"e{i}", project_id="alpha", object_type_id="employee",
                                     properties={"name": name, "team": team, "salary": salary}, created_at=1, updated_at=1))
    db.commit()

SALARY_FILTER = {"condition_type": "object_count",
                 "config": {"object_type_id": "employee", "filters": {"salary": 123456}, "threshold": 1}}
SALARY_UNTYPED = {"condition_type": "object_count", "config": {"filters": {"salary": 123456}, "threshold": 1}}
SALARY_THRESHOLD = {"condition_type": "threshold_crossed",
                    "config": {"object_type_id": "employee", "property": "salary", "operator": ">", "value": 100000}}
TEAM_FILTER = {"condition_type": "object_count",
               "config": {"object_type_id": "employee", "filters": {"team": "red"}, "threshold": 1}}

# The administrator may write and run a condition on salary.
admin_auto = ok(client.post("/automations", json={"display_name": "Admin salary watch", "project_id": "alpha"}), "admin creates an automation")["id"]
ok(client.post(f"/automations/{admin_auto}/conditions", json=SALARY_FILTER), "admin adds a salary condition")
check(ok(client.post(f"/automations/{admin_auto}/run", json={"manual": True}), "admin runs it")["condition_result"] is True,
      "the administrator's salary condition fires")
team_auto = ok(client.post("/automations", json={"display_name": "Team watch", "project_id": "alpha"}), "admin creates a team automation")["id"]
ok(client.post(f"/automations/{team_auto}/conditions", json=TEAM_FILTER), "admin adds a team condition")
chained = ok(client.post("/automations", json={"display_name": "Chained", "project_id": "alpha"}), "admin creates a chained automation")["id"]
ok(client.post(f"/automations/{chained}/conditions", json=TEAM_FILTER), "admin adds a team condition to it")
ok(client.post(f"/automations/{chained}/dependencies", json={"dependent_id": admin_auto}),
   "admin makes the salary watch depend on it")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="am-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    mine = ok(client.post("/automations", json={"display_name": "Analyst watch", "project_id": "alpha"}), "the analyst creates an automation")["id"]
    refused(client.post(f"/automations/{mine}/conditions", json=SALARY_FILTER), "a typed filter on salary is refused")
    refused(client.post(f"/automations/{mine}/conditions", json=SALARY_UNTYPED), "an untyped filter on salary is refused")
    refused(client.post(f"/automations/{mine}/conditions", json=SALARY_THRESHOLD), "a threshold on salary is refused")
    ok(client.post(f"/automations/{mine}/conditions", json=TEAM_FILTER), "a filter on team is allowed")
    check(ok(client.post(f"/automations/{mine}/run", json={"manual": True}), "the analyst runs their automation")
          ["condition_result"] is True, "the team condition still fires")
    check(ok(client.post(f"/automations/{mine}/conditions", json={
        "condition_type": "threshold_crossed",
        "config": {"object_type_id": "employee", "property": "salary", "aggregate": "count", "operator": ">=", "value": 1}}),
        "a count threshold names salary but reads only the count")["condition_type"] == "threshold_crossed",
        "a count threshold is allowed")

    refused(client.post(f"/automations/{admin_auto}/run", json={"manual": True}),
            "running the administrator's salary condition is refused")
    refused(client.post(f"/automations/{chained}/run", json={"manual": True}),
            "running an automation whose dependent reads salary is refused")
    refused(client.post(f"/automations/{team_auto}/dependencies", json={
        "dependent_id": mine, "additional_condition": SALARY_FILTER}), "a dependency's extra condition on salary is refused")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    from app import automate_ops
    runs = db.query(automate_ops.AtmRun).filter(automate_ops.AtmRun.automation_id.in_([admin_auto, chained])).count()
    check(runs == 1, "a refused run records nothing", runs)

print(f"automate masking: {passed} checks passed")
