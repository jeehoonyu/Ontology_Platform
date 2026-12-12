"""GIS displays follow their map layer's project.

`/gis/displays` stored a display against any layer id and listed or returned every display
to every caller, so a user limited to one project could read the names and styling rules of
another project's map layers and attach displays to them. A display on a map layer now
belongs to that layer's project. Each case below failed before the change.

Run from the repository root:  python oms/test_gis_display_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'gis_display_scope.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "gd-org", "display_name": "GIS Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "gd-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for project_id in ("alpha", "beta"):
        db.add(models.ObjectType(id=f"{project_id}_site", project_id=project_id, display_name="Site", description="",
                                 properties={"geometry": {"type": "geo_point"}}, created_at=1, updated_at=1))
        db.add(models.MapLayerDefinition(id=f"{project_id}_layer", project_id=project_id, display_name=f"{project_id} sites",
                                         description=None, object_type_id=f"{project_id}_site", geometry_field="geometry",
                                         filters={}, style={}, visible=True, owner="system", created_at=1, updated_at=1))
    db.commit()

ok(client.post("/gis/displays", json={"id": "alpha_display", "layer_id": "alpha_layer", "name": "Alpha sites"}), "admin adds alpha's display")
ok(client.post("/gis/displays", json={"id": "beta_display", "layer_id": "beta_layer", "name": "Beta secret depots",
                                      "style_rules": {"by": "capacity"}}), "admin adds beta's display")
ok(client.post("/gis/displays", json={"id": "loose_display", "layer_id": "sketch-layer", "name": "Loose"}),
   "a display on a layer id that names no map layer is still accepted")
check(len(ok(client.get("/gis/displays"), "admin lists displays")) == 3, "the administrator sees every display")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["editor"], ["view", "edit"],
                                    organization_id="gd-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    listed = ok(client.get("/gis/displays"), "alpha's analyst lists displays")
    check(sorted(row["id"] for row in listed) == ["alpha_display", "loose_display"], "beta's display is not listed", listed)
    check("Beta secret depots" not in str(listed), "beta's display name does not appear", listed)
    check(ok(client.get("/gis/displays", params={"layer_id": "beta_layer"}), "filter on beta's layer") == [],
          "filtering on beta's layer finds nothing")
    ok(client.get("/gis/displays/beta_display"), "beta's display reads as missing", 404)
    check(ok(client.get("/gis/displays/alpha_display"), "read alpha's display")["layer_id"] == "alpha_layer", "alpha's display reads")
    ok(client.post("/gis/displays", json={"id": "intruder", "layer_id": "beta_layer", "name": "x"}),
       "a display cannot be attached to beta's layer", 403)
    ok(client.post("/gis/displays", json={"id": "alpha_two", "layer_id": "alpha_layer", "name": "Alpha two"}),
       "a display can be attached to alpha's layer")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    check(db.get(models.MapLayerDefinition, "beta_layer") is not None, "beta's layer is untouched")
check(len(ok(client.get("/gis/displays"), "admin lists displays again")) == 4, "only alpha's new display was added")

print(f"gis display project scope: {passed} checks passed")
