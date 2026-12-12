"""Object Views keep to the caller's projects.

audit_tenancy_scope lists object_views_ops among reads that never consulted
semantic_scope. Any caller could read, change or delete any project's object
views, render another project's object with all its properties, and see links
into other projects on a rendered page. A view belongs to its object type's
project, and so do its tabs, widgets, versions and sidebar. Each case below
failed before the change.

Run from the repository root:  python oms/test_object_views_project_scope.py
"""
import os
import tempfile
import uuid

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'object_views_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, production_auth, tenancy  # noqa: E402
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


def missing(response, detail, label):
    check(response.status_code == 404 and response.json().get("detail") == detail, label,
          f"{response.status_code} {response.text[:400]}")


ok(client.post("/tenancy/organizations", json={"id": "ov-org", "display_name": "Views Org"}), "create organization", 201)
for project_id in ("alpha", "beta", "gamma"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "ov-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p in ("alpha", "beta", "gamma"):
        db.add(models.ObjectType(id=f"{p}_case", project_id=p, display_name=f"{p} case", description="",
                                 properties={"title": {"type": "string", "prominent": True}, "secret": {"type": "string"}},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectType(id="gamma_other", project_id="gamma", display_name="gamma other", description="",
                             properties={}, created_at=1, updated_at=1))
    for oid, p, otype in (("a1", "alpha", "alpha_case"), ("a2", "alpha", "alpha_case"),
                          ("b1", "beta", "beta_case"), ("stray", "beta", "alpha_case")):
        db.add(models.ObjectInstance(id=oid, project_id=p, object_type_id=otype,
                                     properties={"title": oid, "secret": f"{p} secret"}, created_at=1, updated_at=1))
    db.add(models.LinkType(id="alpha_rel", project_id="alpha", display_name="related", description=None,
                           source_object_type_id="alpha_case", target_object_type_id="alpha_case",
                           cardinality="MANY_TO_MANY"))
    db.add(models.LinkType(id="cross_rel", project_id="beta", display_name="escalated to", description=None,
                           source_object_type_id="alpha_case", target_object_type_id="beta_case",
                           cardinality="MANY_TO_MANY"))
    db.add(models.LinkInstance(id="la", project_id="alpha", link_type_id="alpha_rel",
                               source_object_id="a1", target_object_id="a2", properties={}, created_at=1))
    db.add(models.LinkInstance(id="lb", project_id="beta", link_type_id="cross_rel",
                               source_object_id="a1", target_object_id="b1", properties={}, created_at=1))
    db.add(models.LinkInstance(id="ly", project_id="alpha", link_type_id="alpha_rel",
                               source_object_id="a1", target_object_id="b1", properties={}, created_at=1))
    # The analyst may also look at gamma, but not change it.
    db.add(tenancy.ProjectMembership(id=uuid.uuid4().hex, project_id="gamma", principal_id="alpha-analyst",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()

# The local administrator (every project) configures a view per project.
for p in ("alpha", "beta", "gamma"):
    ok(client.post("/object-views", json={"id": f"{p}_view", "object_type_id": f"{p}_case"}), f"admin makes {p}'s view")
    ok(client.post(f"/object-views/view/{p}_view/tabs", json={"id": f"{p}_tab", "display_name": "Main"}), f"admin adds {p}'s tab")
    ok(client.post(f"/object-views/tabs/{p}_tab/widgets", json={"id": f"{p}_links", "widget_type": "links"}),
       f"admin adds {p}'s links widget")
ok(client.post("/object-views/view/alpha_view/tabs", json={
    "id": "alpha_escalated", "display_name": "Escalated",
    "conditional_visibility": {"link_conditions": [{"link_type_id": "cross_rel", "exists": True}]}}),
   "admin adds a tab shown only when a cross-project link exists")
ok(client.post("/object-views/view/beta_view/sidebar", json={"config": {"apps": ["x"]}}), "admin adds beta's sidebar")
ok(client.post("/object-views/view/gamma_view/save", json={}), "admin saves gamma's view")
gamma_version = ok(client.get("/object-views/view/gamma_view/versions"), "gamma versions")[0]["id"]
admin_render = ok(client.get("/object-views/alpha_case/a1/rendered"), "admin renders a1")
check(len(admin_render["tabs"]) == 2 and "cross_rel" in admin_render["tabs"][0]["widgets"][0]["resolved"]["links_by_type"],
      "an unscoped caller still sees the cross-project link", admin_render)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                    organization_id="ov-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    # Standard views and schema.
    std = ok(client.get("/object-views/alpha_case/standard"), "standard view of alpha's type")
    check(std["widgets"][1]["config"]["link_type_ids"] == ["alpha_rel"], "beta's link type is left out", std)
    missing(client.get("/object-views/beta_case/standard"), "ObjectType 'beta_case' not found",
            "another project's type answers like a missing one")

    # Listing and reading.
    listed = sorted(v["id"] for v in ok(client.get("/object-views"), "list views"))
    check(listed == ["alpha_view", "gamma_view"], "the list leaves out beta's view", listed)
    missing(client.get("/object-views/by-object-type/beta_case"), "No OvView for object type 'beta_case'",
            "beta's view by type answers like a missing one")
    for path in ("/object-views/view/beta_view", "/object-views/view/beta_view/tabs",
                 "/object-views/view/beta_view/versions", "/object-views/view/beta_view/sidebar"):
        missing(client.get(path), "OvView 'beta_view' not found", f"GET {path} answers like a missing view")
    missing(client.get("/object-views/tabs/beta_tab/widgets"), "OvTab 'beta_tab' not found", "beta's tab")

    # Changing another project's view answers 404 like a missing one.
    for method, path, body, detail in (
        ("patch", "/object-views/view/beta_view", {"auto_publish": False}, "OvView 'beta_view' not found"),
        ("delete", "/object-views/view/beta_view", None, "OvView 'beta_view' not found"),
        ("post", "/object-views/view/beta_view/tabs", {"display_name": "x"}, "OvView 'beta_view' not found"),
        ("post", "/object-views/view/beta_view/save", {}, "OvView 'beta_view' not found"),
        ("post", "/object-views/view/beta_view/sidebar", {"config": {}}, "OvView 'beta_view' not found"),
        ("patch", "/object-views/tabs/beta_tab", {"display_name": "x"}, "OvTab 'beta_tab' not found"),
        ("delete", "/object-views/tabs/beta_tab", None, "OvTab 'beta_tab' not found"),
        ("post", "/object-views/tabs/beta_tab/widgets", {"widget_type": "markdown"}, "OvTab 'beta_tab' not found"),
        ("patch", "/object-views/widgets/beta_links", {"config": {}}, "OvWidget 'beta_links' not found"),
        ("delete", "/object-views/widgets/beta_links", None, "OvWidget 'beta_links' not found"),
    ):
        response = getattr(client, method)(path, **({"json": body} if body is not None else {}))
        missing(response, detail, f"{method} {path}")
    missing(client.post("/object-views", json={"object_type_id": "beta_case"}), "ObjectType 'beta_case' not found",
            "a view over another project's type")

    # A project the analyst may only view: reads work, changes are refused.
    ok(client.get("/object-views/view/gamma_view"), "gamma's view is readable")
    for method, path, body in (
        ("post", "/object-views", {"object_type_id": "gamma_other"}),
        ("patch", "/object-views/view/gamma_view", {"auto_publish": False}),
        ("post", "/object-views/view/gamma_view/tabs", {"display_name": "x"}),
        ("patch", "/object-views/tabs/gamma_tab", {"display_name": "x"}),
        ("post", "/object-views/tabs/gamma_tab/widgets", {"widget_type": "markdown"}),
        ("patch", "/object-views/widgets/gamma_links", {"config": {}}),
        ("post", "/object-views/view/gamma_view/save", {}),
        ("put", f"/object-views/view/gamma_view/versions/{gamma_version}/publish", None),
        ("post", "/object-views/view/gamma_view/sidebar", {"config": {}}),
        ("delete", "/object-views/widgets/gamma_links", None),
        ("delete", "/object-views/tabs/gamma_tab", None),
        ("delete", "/object-views/view/gamma_view", None),
    ):
        response = getattr(client, method)(path, **({"json": body} if body is not None else {}))
        check(response.status_code == 403, f"{method} {path} in a view-only project is refused", response.text[:300])

    # Rendering.
    missing(client.get("/object-views/beta_case/b1/rendered"), "ObjectType 'beta_case' not found",
            "rendering another project's object")
    missing(client.get("/object-views/alpha_case/stray/rendered"), "ObjectInstance 'stray' not found for type",
            "a row of alpha's type stored in beta is not rendered")
    page = ok(client.get("/object-views/alpha_case/a1/rendered"), "alpha renders a1")
    check([t["tab_id"] for t in page["tabs"]] == ["alpha_tab"],
          "a tab shown only by a link into beta stays hidden", page["tabs"])
    check(page["tabs"][0]["widgets"][0]["resolved"]["links_by_type"] == {"alpha_rel": ["a2"]},
          "the links widget lists only links and objects inside alpha", page["tabs"][0]["widgets"])
    panel = ok(client.get("/object-views/alpha_case/form-factor/panel", params={"object_id": "stray"}), "panel for stray")
    check(panel["property_values"] is None, "a panel does not show another project's object", panel)
    panel = ok(client.get("/object-views/alpha_case/form-factor/panel", params={"object_id": "a1"}), "panel for a1")
    check(panel["property_values"] == {"title": "a1"}, "a panel shows alpha's own object", panel)

    # The analyst's own work, attributed to them.
    ok(client.post("/object-views/view/alpha_view/save", json={}), "alpha saves its view")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    actors = {r.actor for r in db.query(models_action.AuditLog).filter(
        models_action.AuditLog.event_type == "object_views.version.saved",
        models_action.AuditLog.subject_id == "alpha_view").all()}
check(actors == {"alpha-analyst"}, "the audit log names the caller, not 'system'", actors)
check(ok(client.get("/object-views/view/gamma_view"), "gamma's view is still there")["id"] == "gamma_view",
      "the refused delete left gamma's view in place")

print(f"OBJECT VIEWS PROJECT SCOPE verified: {passed} assertions passed.")
