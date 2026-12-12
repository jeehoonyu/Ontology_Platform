"""Notepad live blocks and GIS routes keep to the caller's projects and masks.

audit_tenancy_scope lists notepad, notepad_ops and gis_ops among reads that never
consulted semantic_scope. A Notepad render resolved any project's object, with
every property, and counted, summed and charted any project's object type. GIS
routing, value styling and the time-window spatial query read any project's
objects, walked links from other projects, and returned or computed over
properties marked sensitive. Each case below failed before the change.

Run from the repository root:  python oms/test_notepad_gis_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'notepad_gis_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, production_auth  # noqa: E402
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


def refused(response, label, fields=None):
    check(response.status_code == 403, label, f"{response.status_code} {response.text[:400]}")
    if fields is not None:
        detail = response.json().get("detail") or {}
        check(isinstance(detail, dict) and detail.get("fields") == fields, f"{label} names {fields}", detail)


ok(client.post("/tenancy/organizations", json={"id": "np-org", "display_name": "Notepad Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "np-org", "display_name": project_id}),
       f"create project {project_id}", 201)

CASE_PROPS = {"title": {"type": "string"}, "region": {"type": "string"},
              "salary": {"type": "number", "sensitive": True}}
SITE_PROPS = {"name": {"type": "string"}, "category": {"type": "string"}, "ts": {"type": "number"},
              "salary": {"type": "number", "sensitive": True}, "geometry": {"type": "geopoint"}}


def point(lon, lat):
    return {"type": "Point", "coordinates": [lon, lat]}


with SessionLocal() as db:
    for p in ("alpha", "beta"):
        db.add(models.ObjectType(id=f"{p}_case", project_id=p, display_name=f"{p} case", description="",
                                 properties=CASE_PROPS, created_at=1, updated_at=1))
    db.add(models.ObjectType(id="alpha_site", project_id="alpha", display_name="site", description="",
                             properties=SITE_PROPS, created_at=1, updated_at=1))
    db.add(models.ObjectType(id="beta_site", project_id="beta", display_name="site", description="",
                             properties=SITE_PROPS, created_at=1, updated_at=1))
    db.add(models.ObjectType(id="alpha_hidden_site", project_id="alpha", display_name="hidden site", description="",
                             properties={"geometry": {"type": "geopoint", "sensitive": True}}, created_at=1, updated_at=1))
    for oid, p, otype, region, salary in (("a1", "alpha", "alpha_case", "north", 100), ("a2", "alpha", "alpha_case", "south", 200),
                                          ("stray", "beta", "alpha_case", "north", 5000), ("b1", "beta", "beta_case", "east", 900)):
        db.add(models.ObjectInstance(id=oid, project_id=p, object_type_id=otype,
                                     properties={"title": oid, "region": region, "salary": salary},
                                     created_at=1, updated_at=1))
    for oid, p, otype, lon, cat in (("s1", "alpha", "alpha_site", 0.0, "depot"), ("s2", "alpha", "alpha_site", 0.0, "shop"),
                                    ("s3", "alpha", "alpha_site", 0.001, "shop"), ("sx", "beta", "alpha_site", 0.0005, "depot"),
                                    ("bs", "beta", "beta_site", 0.0, "depot")):
        lat = 1.0 if oid == "s2" else 0.0
        db.add(models.ObjectInstance(id=oid, project_id=p, object_type_id=otype,
                                     properties={"name": oid, "category": cat, "ts": 1000, "salary": 7,
                                                 "geometry": point(lon, lat)}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="h1", project_id="alpha", object_type_id="alpha_hidden_site",
                                 properties={"geometry": point(0, 0)}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="h2", project_id="alpha", object_type_id="alpha_hidden_site",
                                 properties={"geometry": point(0, 1)}, created_at=1, updated_at=1))
    db.add(models.LinkType(id="road", project_id="alpha", display_name="road", description=None,
                           source_object_type_id="alpha_site", target_object_type_id="alpha_site",
                           cardinality="MANY_TO_MANY"))
    db.add(models.LinkType(id="beta_road", project_id="beta", display_name="road", description=None,
                           source_object_type_id="alpha_site", target_object_type_id="alpha_site",
                           cardinality="MANY_TO_MANY"))
    for lid, p, lt, a, b in (("l12", "alpha", "road", "s1", "s2"), ("l23", "alpha", "road", "s2", "s3"),
                             ("l13", "beta", "beta_road", "s1", "s3")):
        db.add(models.LinkInstance(id=lid, project_id=p, link_type_id=lt, source_object_id=a,
                                   target_object_id=b, properties={}, created_at=1))
    db.commit()

BLOCKS = [
    {"type": "heading", "content": "Weekly"},
    {"type": "object_reference", "object_id": "a1"},
    {"type": "object_reference", "object_id": "b1"},
    {"type": "object_reference", "object_id": "stray"},
    {"type": "object_table", "object_type_id": "alpha_case"},
    {"type": "object_table", "object_type_id": "beta_case"},
    {"type": "metric", "object_type_id": "alpha_case", "agg": "count"},
    {"type": "metric", "object_type_id": "alpha_case", "agg": "sum", "field": "salary"},
]
FULL_BLOCKS = BLOCKS + [
    {"type": "chart", "object_type_id": "alpha_case", "group_by": "region"},
    {"type": "chart", "object_type_id": "alpha_case", "group_by": "salary"},
    {"type": "metric", "object_type_id": "alpha_case", "agg": "count", "filters": {"salary": 100}},
    {"type": "chart", "object_type_id": "beta_case", "group_by": "region"},
]
ok(client.post("/notepad/documents", json={"id": "doc", "title": "Weekly", "blocks": BLOCKS, "project_id": "alpha"}), "admin makes a document", 201)
ok(client.post("/notepad/documents", json={"id": "full", "title": "Full", "blocks": FULL_BLOCKS, "project_id": "alpha"}), "admin makes a full document", 201)

# The local administrator reaches every project and is cleared for sensitive values.
admin = ok(client.get("/notepad/documents/doc/render"), "admin renders")["blocks"]
check(admin[2]["exists"] and admin[2]["resolved"]["salary"] == 900, "admin resolves beta's object", admin[2])
check(admin[5]["row_count"] == 1 and admin[7]["value"] == 300, "admin counts beta and sums salary", admin)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                    organization_id="np-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    # --- Notepad render -------------------------------------------------
    blocks = ok(client.get("/notepad/documents/doc/render"), "analyst renders")["blocks"]
    check(blocks[1]["exists"] and blocks[1]["resolved"] == {"title": "a1", "region": "north", "salary": "***"},
          "alpha's object resolves with its sensitive value masked", blocks[1])
    check(blocks[2] == {"type": "object_reference", "object_id": "b1", "resolved": None, "exists": False},
          "beta's object reads as missing", blocks[2])
    check(blocks[3]["exists"] is False, "a beta row of alpha's type reads as missing", blocks[3])
    check(blocks[4]["row_count"] == 2 and sorted(blocks[4]["sample_ids"]) == ["a1", "a2"],
          "alpha's table leaves out the beta row", blocks[4])
    check(blocks[5]["row_count"] == 0 and blocks[5]["sample_ids"] == [], "beta's table reads as empty", blocks[5])
    check(blocks[6]["value"] == 2, "count covers alpha's rows only", blocks[6])
    check(blocks[7]["value"] is None and blocks[7]["masked_fields"] == ["salary"], "a sum over a masked field is withheld", blocks[7])

    full = ok(client.post("/notepad/documents/full/render-full", json={}), "analyst renders in full")
    fb = full["blocks"]
    check(fb[1]["resolved"]["salary"] == "***" and fb[2]["exists"] is False, "full render masks and hides objects", fb[:3])
    check("900" not in full["markdown_export"] and "5000" not in full["markdown_export"]
          and "'salary': 100" not in full["markdown_export"], "the markdown export carries no hidden or masked value",
          full["markdown_export"])
    check(fb[4]["row_count"] == 2 and fb[5]["row_count"] == 0, "full render tables keep to alpha", fb[4:6])
    check(fb[7]["value"] is None and fb[7]["masked_fields"] == ["salary"], "full render withholds a masked sum", fb[7])
    series = sorted((s["group"], s["value"]) for s in fb[8]["series"])
    check(series == [("north", 1), ("south", 1)], "a chart counts alpha's rows only", fb[8])
    check(fb[9]["series"] == [] and fb[9]["masked_fields"] == ["salary"], "a chart grouped by a masked field is withheld", fb[9])
    check(fb[10]["value"] is None and fb[10]["masked_fields"] == ["salary"], "a metric filtered on a masked field is withheld", fb[10])
    check(fb[11]["series"] == [], "a chart over beta's type reads as empty", fb[11])

    # Notepad audit names the caller.
    ok(client.post("/notepad/documents", json={"id": "mine", "title": "Mine", "project_id": "alpha"}), "analyst makes a document", 201)
    ok(client.post("/notepad/documents/mine/export", json={"format": "pdf"}), "analyst exports")
    with SessionLocal() as db:
        actors = {row.event_type: row.actor for row in db.query(models_action.AuditLog)
                  .filter(models_action.AuditLog.subject_id == "mine").all()}
    check(actors == {"notepad.document.created": "alpha-analyst", "notepad.document.exported": "alpha-analyst"},
          "Notepad audit records the caller", actors)

    # --- GIS routing ----------------------------------------------------
    route = ok(client.post("/gis/route", json={"object_type_id": "alpha_site", "start_object_id": "s1",
                                               "end_object_id": "s3"}), "route within alpha")
    check(route["path"] == ["s1", "s2", "s3"] and route["edges"] == 2,
          "the route ignores the shortcut link beta owns", route)
    check(client.post("/gis/route", json={"object_type_id": "alpha_site", "start_object_id": "s1",
                                          "end_object_id": "sx"}).status_code == 404,
          "a beta row of alpha's type is not a route end")
    refused(client.post("/gis/route", json={"object_type_id": "beta_site", "start_object_id": "bs",
                                            "end_object_id": "bs"}), "routing over beta's type")
    refused(client.post("/gis/route", json={"object_type_id": "alpha_hidden_site", "start_object_id": "h1",
                                            "end_object_id": "h2"}), "routing over a masked geometry", ["geometry"])

    # --- GIS value styling ----------------------------------------------
    styled = ok(client.post("/gis/style/evaluate", json={
        "object_type_id": "alpha_site", "field": "category",
        "stops": [{"value": "depot", "color": "red"}]}), "style alpha's sites")
    check(sorted(r["id"] for r in styled["results"]) == ["s1", "s2", "s3"], "styling leaves out the beta row", styled)
    refused(client.post("/gis/style/evaluate", json={"object_type_id": "alpha_site", "field": "salary",
                                                     "stops": [{"max": 10, "color": "red"}]}),
            "styling by a masked field", ["salary"])
    refused(client.post("/gis/style/evaluate", json={"object_type_id": "beta_site", "field": "category",
                                                     "stops": []}), "styling beta's type")
    plain = ok(client.post("/gis/style/evaluate", json={"field": "v", "features": [{"id": "f", "properties": {"v": 1}}],
                                                        "stops": [{"max": 5, "color": "blue"}]}), "style supplied features")
    check(plain["results"][0]["color"] == "blue", "supplied features need no project", plain)

    # --- GIS temporal spatial query -------------------------------------
    window = {"object_type_id": "alpha_site", "time_field": "ts", "start_ms": 0, "end_ms": 5000,
              "bbox": [-1, -1, 1, 2]}
    temporal = ok(client.post("/gis/spatial-query-temporal", json=window), "temporal query on alpha's sites")
    ids = sorted(o["id"] for o in temporal["objects"])
    check(ids == ["s1", "s2", "s3"], "the temporal query leaves out the beta row", ids)
    check(all(o["properties"]["salary"] == "***" for o in temporal["objects"]), "returned sites mask the sensitive value",
          temporal["objects"])
    refused(client.post("/gis/spatial-query-temporal", json={**window, "time_field": "salary"}),
            "a time window over a masked field", ["salary"])
    refused(client.post("/gis/spatial-query-temporal", json={**window, "object_type_id": "beta_site"}),
            "a temporal query over beta's type")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"\nNotepad and GIS project scope verified: {passed} assertions passed.")
