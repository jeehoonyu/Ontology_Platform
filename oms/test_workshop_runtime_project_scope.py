"""Workshop's live variables and widgets keep to the module's project and the caller's mask.

The Workshop runtime checked that an object set's *type* belonged to the module's
project, then read every row of that type: rows that live in another project came
back too. An object_property variable resolved any project's object by id, and a
function variable aggregated every instance of its type. None of them applied
property masking, so a caller without view_sensitive saw sensitive values in an
object set, read them through object_property, and summed or filtered on them.
Carbon reuses the same resolver, so it leaked the same way. Each case below
failed before the change.

Run from the repository root:  python oms/test_workshop_runtime_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'workshop_runtime_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, ontology_functions, production_auth  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "ws-org", "display_name": "Workshop Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "ws-org", "display_name": project_id}),
       f"create project {project_id}", 201)

CASE_PROPS = {"title": {"type": "string"}, "region": {"type": "string"},
              "salary": {"type": "number", "sensitive": True}}

with SessionLocal() as db:
    db.add(models.ObjectType(id="alpha_case", project_id="alpha", display_name="case", description="",
                             properties=CASE_PROPS, created_at=1, updated_at=1))
    for oid, p, region, salary in (("a1", "alpha", "north", 100), ("a2", "alpha", "south", 200),
                                   ("stray", "beta", "north", 5000)):
        db.add(models.ObjectInstance(id=oid, project_id=p, object_type_id="alpha_case",
                                     properties={"title": oid, "region": region, "salary": salary},
                                     created_at=1, updated_at=1))
    # A legacy type records its project only in __manager, and its rows were never given one.
    db.add(models.ObjectType(id="legacy_case", display_name="legacy", description="",
                             properties={"title": {"type": "string"}, "__manager": {"project_id": "alpha"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="old1", object_type_id="legacy_case", properties={"title": "old1"},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="old-beta", project_id="beta", object_type_id="legacy_case",
                                 properties={"title": "old-beta"}, created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(id="case_count", display_name="count", kind="compute",
                                               object_type_id="alpha_case", expression={"op": "count"},
                                               input_schema={}, created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(id="salary_total", display_name="total", kind="compute",
                                               object_type_id="alpha_case", expression={"op": "sum", "field": "salary"},
                                               input_schema={}, created_at=1, updated_at=1))
    db.commit()

VARIABLES = {
    "cases": {"definition_type": "object_set", "object_type_id": "alpha_case"},
    "north": {"definition_type": "object_set", "object_type_id": "alpha_case", "filters": {"region": "north"}},
    "rich": {"definition_type": "object_set", "object_type_id": "alpha_case", "filters": {"salary": 5000}},
    "case_total": {"definition_type": "object_set_aggregation", "object_type_id": "alpha_case", "op": "count"},
    "salary_sum": {"definition_type": "object_set_aggregation", "object_type_id": "alpha_case", "op": "sum", "field": "salary"},
    "rich_count": {"definition_type": "object_set_aggregation", "object_type_id": "alpha_case", "op": "count",
                   "filters": {"salary": 100}},
    "a1_title": {"definition_type": "object_property", "object_id": "a1", "property": "title"},
    "a1_salary": {"definition_type": "object_property", "object_id": "a1", "property": "salary"},
    "stray_title": {"definition_type": "object_property", "object_id": "stray", "property": "title"},
    "fn_count": {"definition_type": "function", "function_id": "case_count"},
    "legacy": {"definition_type": "object_set", "object_type_id": "legacy_case"},
    "old1_title": {"definition_type": "object_property", "object_id": "old1", "property": "title"},
    "old_beta_title": {"definition_type": "object_property", "object_id": "old-beta", "property": "title"},
    "fn_salary": {"definition_type": "function", "function_id": "salary_total"},
}
WIDGETS = [
    {"type": "object_table", "title": "All", "object_type_id": "alpha_case"},
    {"type": "object_table", "title": "Rich", "object_type_id": "alpha_case", "filters": {"salary": 5000}},
    {"type": "metric", "title": "Total", "variable": "salary_sum"},
]
ok(client.post("/apps/workshop", json={"id": "console", "project_id": "alpha", "display_name": "Console",
                                       "variables": VARIABLES, "widgets": WIDGETS}), "admin makes a module")
# The create schema drops a widget's filters; an update keeps raw widgets, so filters reach the runtime.
ok(client.patch("/apps/workshop/console", json={"widgets": WIDGETS}), "admin sets raw widgets")
ok(client.post("/apps/carbon", json={"id": "hub", "project_id": "alpha", "display_name": "Hub", "module_ids": ["console"],
                                     "navigation": {"home": "console", "sections": []}}), "admin makes a Carbon workspace")


def names(var):
    return sorted(o["id"] for o in var["objects"])


ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "execute"],
                                    organization_id="ws-org", project_ids=["alpha"])
CLEARED = production_auth.Principal("alpha-cleared", "Alpha cleared", None, ["operator"],
                                    ["view", "execute", "view_sensitive"], organization_id="ws-org", project_ids=["alpha"])

app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    v = ok(client.post("/apps/workshop/console/resolve", json={"state": {}}), "analyst resolves")["variables"]
    check(names(v["cases"]) == ["a1", "a2"] and v["cases"]["count"] == 2,
          "an object set leaves out the row that lives in beta", v["cases"])
    check(all(o["properties"]["salary"] == "***" for o in v["cases"]["objects"]),
          "an object set masks the sensitive value", v["cases"]["objects"])
    check(v["cases"]["objects"][0]["properties"]["title"] in {"a1", "a2"}, "unmasked values still come back", v["cases"])
    check(names(v["north"]) == ["a1"], "a filtered object set stays in alpha", v["north"])
    check(v["rich"] == {"object_type_id": "alpha_case", "count": None, "objects": [], "masked_fields": ["salary"]},
          "filtering on a masked field returns nothing and names the field", v["rich"])
    check(v["case_total"] == 2, "a count covers alpha's rows only", v["case_total"])
    check(v["salary_sum"] is None, "a sum over a masked field resolves to nothing", v["salary_sum"])
    check(v["rich_count"] is None, "a count filtered on a masked field resolves to nothing", v["rich_count"])
    check(v["a1_title"] == "a1", "an alpha object's property resolves", v["a1_title"])
    check(v["a1_salary"] == "***", "an alpha object's sensitive property is masked", v["a1_salary"])
    check(v["stray_title"] is None, "an object that lives in beta reads as missing", v["stray_title"])
    check(v["fn_count"] == 2, "a function counts alpha's rows only", v["fn_count"])
    check(names(v["legacy"]) == ["old1"], "a legacy type's unrecorded rows stay visible, beta's row does not", v["legacy"])
    check(v["old1_title"] == "old1" and v["old_beta_title"] is None, "the same rule holds for one object", v)
    check(v["fn_salary"] is None, "a function summing a masked field resolves to nothing", v["fn_salary"])

    r = ok(client.post("/apps/workshop/console/render-live", json={"state": {}}), "analyst renders")
    widgets = {w["title"]: w for w in r["widgets"]}
    check(widgets["All"]["row_count"] == 2 and sorted(widgets["All"]["sample_ids"]) == ["a1", "a2"],
          "a table widget stays in alpha", widgets["All"])
    check(widgets["Rich"]["row_count"] is None and widgets["Rich"]["masked_fields"] == ["salary"],
          "a table widget filtered on a masked field is withheld", widgets["Rich"])
    check(widgets["Total"]["value"] is None, "a metric bound to a masked sum shows nothing", widgets["Total"])

    e = ok(client.post("/apps/workshop/console/event", json={"state": {}, "events": [
        {"type": "set_variable", "target": "x", "value": 1}]}), "analyst fires an event")
    check(e["variables"]["salary_sum"] is None and names(e["variables"]["cases"]) == ["a1", "a2"],
          "the event's re-resolve applies the same scope and mask", e["variables"]["cases"])

    opened = ok(client.post("/apps/carbon/hub/open/console", json={"state": {}}), "analyst opens in Carbon")
    cv = opened["rendered"]["variables"]
    check(names(cv["cases"]) == ["a1", "a2"] and cv["a1_salary"] == "***" and cv["salary_sum"] is None,
          "Carbon's open uses the caller's scope and mask", cv)
    nav = ok(client.post("/apps/carbon/hub/navigate", json={
        "from_module_id": "console", "to_module_id": "console",
        "output_bindings": [{"source_output": "a1_salary", "target_input": "s"}], "state": {}}),
        "analyst navigates in Carbon")
    check(nav["typed_inputs"] == {"s": "***"}, "Carbon's navigation passes the masked value on", nav)

    app.dependency_overrides[production_auth.current_principal] = lambda: CLEARED
    c = ok(client.post("/apps/workshop/console/resolve", json={"state": {}}), "cleared caller resolves")["variables"]
    check(c["salary_sum"] == 300 and c["fn_salary"] == 300, "a cleared caller sums alpha's salaries only", c)
    check(c["a1_salary"] == 100 and names(c["rich"]) == [], "a cleared caller reads and filters the value in alpha", c["rich"])
    check(c["rich_count"] == 1, "a cleared caller's filtered count stays in alpha", c["rich_count"])
    check(c["stray_title"] is None, "beta's object stays missing for a cleared caller", c["stray_title"])
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"workshop runtime project scope: {passed} checks passed")
