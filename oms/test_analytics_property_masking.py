"""Saved Quiver and Fusion analyses respect sensitive-property masking.

`/analytics/quiver/{id}/compute` returned every value of its time and value fields, and
`/analytics/fusion/{id}/evaluate` summed, averaged and took the minimum or maximum of any
property, so a caller without `view_sensitive` could read a sensitive property's values
or totals through a saved analysis. Each case below failed before the change.

Run from the repository root:  python oms/test_analytics_property_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'analytics_masking.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "am-org", "display_name": "Masking Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "am-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="employee", project_id="alpha", display_name="Employee", description="",
                             properties={"day": {"type": "number"}, "hours": {"type": "number"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for i, (day, hours, salary) in enumerate([(1, 8, 100), (2, 6, 300)], start=1):
        db.add(models.ObjectInstance(id=f"e{i}", project_id="alpha", object_type_id="employee",
                                     properties={"day": day, "hours": hours, "salary": salary}, created_at=1, updated_at=1))
    db.commit()

for analysis_id, value_field in (("hours_by_day", "hours"), ("salary_by_day", "salary")):
    ok(client.post("/analytics/quiver", json={"id": analysis_id, "display_name": analysis_id, "object_type_id": "employee",
                                              "time_field": "day", "value_field": value_field}), f"create {analysis_id}")
ok(client.post("/analytics/quiver", json={"id": "by_salary", "display_name": "by salary", "object_type_id": "employee",
                                          "time_field": "salary", "value_field": "hours"}), "create an analysis timed by salary")
CELLS = {"A1": "=COUNT(employee)", "A2": "=SUM(employee.hours)", "A3": "=SUM(employee.salary)",
         "A4": "=AVG(employee.salary)", "A5": "=MIN(employee.salary)", "A6": "=MAX(employee.salary)"}
ok(client.post("/analytics/fusion", json={"id": "payroll", "display_name": "Payroll", "object_type_id": "employee",
                                          "cells": CELLS}), "create the payroll workbook")

admin = ok(client.post("/analytics/fusion/payroll/evaluate"), "admin evaluates the workbook")["results"]
check(admin == {"A1": 2, "A2": 14, "A3": 400, "A4": 200, "A5": 100, "A6": 300}, "the administrator is cleared", admin)
check(ok(client.post("/analytics/quiver/salary_by_day/compute"), "admin computes salary")["stats"]["max"] == 300,
      "the administrator reads salary")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "execute"],
                                    organization_id="am-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    seen = ok(client.post("/analytics/fusion/payroll/evaluate"), "alpha's analyst evaluates the workbook")["results"]
    check(seen["A1"] == 2 and seen["A2"] == 14, "count and unmasked sums still evaluate", seen)
    check(all(seen[ref] is None for ref in ("A3", "A4", "A5", "A6")), "aggregates over salary evaluate to nothing", seen)

    hours = ok(client.post("/analytics/quiver/hours_by_day/compute"), "compute hours by day")
    check(hours["stats"]["avg"] == 7 and "salary" not in str(hours["series"]), "an unmasked analysis still computes", hours)
    for analysis_id in ("salary_by_day", "by_salary"):
        refused = client.post(f"/analytics/quiver/{analysis_id}/compute")
        check(refused.status_code == 403 and refused.json()["detail"]["fields"] == ["salary"] and "300" not in refused.text,
              f"{analysis_id} is refused", refused.text)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"analytics property masking: {passed} checks passed")
