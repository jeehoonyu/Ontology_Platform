"""The Quiver time-series library reads only what the caller may see.

`POST /quiver/timeseries/from-objects` and `POST /quiver/object-sets/aggregate-to-chart` read
any object type in any project, with every property unmasked, and counted rows of the type
recorded in other projects. `/analytics/quiver` already answered 404 for another project's
type; these two now do the same, read rows only from the type's own project, and refuse a
request that computes over a property masked for the caller. Each case below failed before.

Run from the repository root:  python oms/test_quiver_library_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'quiver_scope.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "qv-org", "display_name": "Quiver Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "qv-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="alpha_meter", project_id="alpha", display_name="Meter", description="",
                             properties={"ts": {"type": "number"}, "reading": {"type": "number"},
                                         "site": {"type": "string"},
                                         "tariff": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="beta_trade", project_id="beta", display_name="Trade", description="",
                             properties={"ts": {"type": "number"}, "pnl": {"type": "number"}, "desk": {"type": "string"}},
                             created_at=1, updated_at=1))
    for i, (ts, reading, site) in enumerate([(1, 10, "north"), (2, 20, "south"), (3, 30, "north")], start=1):
        db.add(models.ObjectInstance(id=f"m{i}", project_id="alpha", object_type_id="alpha_meter",
                                     properties={"ts": ts, "reading": reading, "site": site, "tariff": 7 * i},
                                     created_at=1, updated_at=1))
    # A row of alpha's type recorded in beta is not alpha's.
    db.add(models.ObjectInstance(id="m-stray", project_id="beta", object_type_id="alpha_meter",
                                 properties={"ts": 4, "reading": 999, "site": "north", "tariff": 0}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="t1", project_id="beta", object_type_id="beta_trade",
                                 properties={"ts": 1, "pnl": 123456, "desk": "secret desk"}, created_at=1, updated_at=1))
    db.commit()

SERIES = {"object_type_id": "alpha_meter", "time_field": "ts", "value_field": "reading"}
CHART = {"object_type_id": "alpha_meter", "group_by": "site", "metric": "reading", "agg": "sum"}

admin = ok(client.post("/quiver/timeseries/from-objects", json=SERIES), "admin reads alpha's series")
check([p["v"] for p in admin["series"]] == [10, 20, 30], "the row recorded in beta is not part of alpha's series", admin)
chart = ok(client.post("/quiver/object-sets/aggregate-to-chart", json=CHART), "admin charts alpha's meters")
check({s["category"]: s["value"] for s in chart["series"]} == {"north": 40.0, "south": 20.0},
      "the chart counts only alpha's rows", chart)
ok(client.post("/quiver/timeseries/from-objects", json={**SERIES, "value_field": "tariff"}), "admin may chart a sensitive field")
ok(client.post("/quiver/timeseries/from-objects", json={**SERIES, "object_type_id": "no_such_type"}), "a missing type", 404)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view"],
                                    organization_id="qv-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    ok(client.post("/quiver/timeseries/from-objects",
                   json={"object_type_id": "beta_trade", "time_field": "ts", "value_field": "pnl"}),
       "beta's type reads as missing for a series", 404)
    hidden = client.post("/quiver/object-sets/aggregate-to-chart",
                         json={"object_type_id": "beta_trade", "group_by": "desk", "metric": "pnl", "agg": "sum"})
    check(hidden.status_code == 404 and "secret desk" not in hidden.text, "beta's type reads as missing for a chart", hidden.text)

    seen = ok(client.post("/quiver/timeseries/from-objects", json=SERIES), "alpha's analyst reads alpha's series")
    check([p["v"] for p in seen["series"]] == [10, 20, 30], "alpha's series still reads", seen)
    check(ok(client.post("/quiver/object-sets/aggregate-to-chart", json={**CHART, "agg": "count", "metric": None}),
             "count by site")["count"] == 2, "an unmasked chart still computes")

    for label, body, url in (
        ("a series over a masked value", {**SERIES, "value_field": "tariff"}, "/quiver/timeseries/from-objects"),
        ("a series filtered on a masked field", {**SERIES, "filters": {"tariff": 7}}, "/quiver/timeseries/from-objects"),
        ("a chart summing a masked field", {**CHART, "metric": "tariff"}, "/quiver/object-sets/aggregate-to-chart"),
        ("a chart grouped by a masked field", {**CHART, "group_by": "tariff"}, "/quiver/object-sets/aggregate-to-chart"),
    ):
        refused = client.post(url, json=body)
        check(refused.status_code == 403 and refused.json()["detail"]["fields"] == ["tariff"], f"{label} is refused", refused.text)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"quiver library project scope: {passed} checks passed")
