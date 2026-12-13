"""GIS displays follow their map layer's project.

`/gis/displays` stored a display against any layer id and listed or returned every display
to every caller, so a user limited to one project could read the names and styling rules of
another project's map layers and attach displays to them. A display on a map layer now
belongs to that layer's project, and one on any other layer id names its own project (the
default is `default`) instead of being visible to everyone. Each case below failed before
the change.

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
loose = ok(client.post("/gis/displays", json={"id": "loose_display", "layer_id": "sketch-layer", "name": "Loose"}),
           "a display on a layer id that names no map layer is still accepted")
check(loose["project_id"] == "default", "it lands in the default project", loose)
ok(client.post("/gis/displays", json={"id": "wrong_project", "layer_id": "beta_layer", "name": "x", "project_id": "alpha"}),
   "a display on beta's layer cannot be filed under alpha", 409)
check(len(ok(client.get("/gis/displays"), "admin lists displays")) == 3, "the administrator sees every display")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["editor"], ["view", "edit"],
                                    organization_id="gd-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    listed = ok(client.get("/gis/displays"), "alpha's analyst lists displays")
    check(sorted(row["id"] for row in listed) == ["alpha_display"], "beta's and the default project's displays are not listed", listed)
    ok(client.get("/gis/displays/loose_display"), "a display in a project the analyst lacks reads as missing", 404)
    taken = ok(client.post("/gis/displays", json={"id": "beta_display", "layer_id": "alpha_layer", "name": "x"}),
               "reusing beta's display id", 400)
    check("taken" in taken["detail"], "the id is refused as taken without saying whose", taken)
    sketch = ok(client.post("/gis/displays", json={"id": "alpha_sketch", "layer_id": "scratch", "name": "Sketch",
                                                   "project_id": "alpha"}), "a loose display filed under alpha")
    check(sketch["project_id"] == "alpha", "it records alpha", sketch)
    ok(client.post("/gis/displays", json={"id": "beta_sketch", "layer_id": "scratch", "name": "x", "project_id": "beta"}),
       "a loose display cannot be filed under beta", 403)
    ok(client.post("/gis/displays/loose_display/project", json={"project_id": "alpha"}),
       "the analyst cannot pull another project's display into alpha", 404)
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
check(len(ok(client.get("/gis/displays"), "admin lists displays again")) == 5, "only alpha's two new displays were added")

# A display made before migration 0065 on a loose layer id has no project; only a principal
# who holds every project reaches it, and assigning it is audited.
from app import gis_ops, models_action  # noqa: E402
with SessionLocal() as db:
    db.add(gis_ops.GisDisplay(id="legacy", layer_id="old-sketch", name="Legacy", symbol="circle", style_rules={},
                              created_at=1, project_id=None))
    db.commit()
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    ok(client.get("/gis/displays/legacy"), "an unassigned display reads as missing to a project member", 404)
    ok(client.post("/gis/displays/legacy/project", json={"project_id": "alpha"}), "nor can they claim it", 404)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
moved = ok(client.post("/gis/displays/legacy/project", json={"project_id": "alpha"}), "the administrator assigns it to alpha")
check(moved["project_id"] == "alpha", "it now belongs to alpha", moved)
ok(client.post("/gis/displays/alpha_display/project", json={"project_id": "beta"}),
   "a display on alpha's map layer stays in alpha", 409)
with SessionLocal() as db:
    entry = db.query(models_action.AuditLog).filter(models_action.AuditLog.subject_id == "legacy",
                                                    models_action.AuditLog.event_type == "gis.display.project_assigned").one()
check(entry.payload == {"from": None, "to": "alpha", "project_id": "alpha"}, "the assignment is audited", entry.payload)
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    check(ok(client.get("/gis/displays/legacy"), "the analyst reads it once it is in alpha")["id"] == "legacy", "legacy in alpha")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"gis display project scope: {passed} checks passed")
