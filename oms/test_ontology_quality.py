"""Stored data meets its declared rules, a manifest is checked for what install trusts,
and known modelling pitfalls are named.

I3, I4 and I5 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.

  I3  A value rule added after the data was written was enforced on the next write
      only. The health run now counts stored values that break enum, pattern, minimum,
      maximum, min_length or max_length, ignores archived properties as the write path
      does, and renders its data findings as a SHACL validation report.
  I4  Package validation refuses an unknown base type, an invalid pattern, a primary
      key that cannot be a key, duplicate link or action ids, an action mutation aimed
      at a type the package lacks, and a package naming itself. Install now points an
      action's mutations at the installed copy of the type, so the installed action
      runs; before, it still named the source project's type and failed.
  I5  The OOPS! catalogue pitfalls that apply here are reported by code.

  python oms/test_ontology_quality.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'quality.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_pitfalls, production_auth, runtime, tenancy  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.ontology_packages import _validate_manifest  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


client = TestClient(app)
for organization in ({"id": "acme", "display_name": "Acme"}, {"id": "other_org", "display_name": "Other"}):
    ok(client.post("/tenancy/organizations", json=organization), "create organization", 201)
for project in ({"id": "desk", "organization_id": "acme", "display_name": "Desk"},
                {"id": "clean", "organization_id": "acme", "display_name": "Clean"},
                {"id": "branch", "organization_id": "acme", "display_name": "Branch"},
                {"id": "outside", "organization_id": "other_org", "display_name": "Outside"}):
    ok(client.post("/tenancy/projects", json=project), "create project", 201)

SCHEMA = {
    "symbol": {"type": "string", "required": True, "pattern": "^[A-Z]+$", "max_length": 5},
    "sector": {"type": "string", "enum": ["Energy", "Technology"]},
    "pe": {"type": "number", "minimum": 0, "maximum": 200},
    "note": {"type": "string", "min_length": 3},
    "retired": {"type": "string", "enum": ["x"], "status": "archived"},
    "account": {"type": "string", "pattern": "^ACC-", "sensitive": True},
}
ROWS = [
    ("o1", {"symbol": "AAPL", "sector": "Technology", "pe": 30, "note": "fine", "account": "SECRET-9"}),  # conforms but for a sensitive value
    ("o2", {"symbol": "msft", "sector": "Technology", "pe": 35}),                            # pattern
    ("o3", {"symbol": "TOOLONG", "sector": "Utilities", "pe": -1, "note": "okay"}),            # max_length, enum, minimum
    ("o4", {"symbol": "XOM", "sector": "Energy", "pe": 900, "note": "no", "retired": "y"}),  # maximum, min_length; archived ignored
    ("o5", {"sector": "Energy", "pe": "high"}),                                              # required missing, type mismatch
]
with SessionLocal() as db:
    for project_id, principal_id, role in (("desk", "alice", "publisher"), ("clean", "alice", "publisher"),
                                           ("branch", "alice", "publisher"), ("outside", "carol", "editor")):
        db.add(tenancy.ProjectMembership(id=f"m_{project_id}_{principal_id}", project_id=project_id, principal_id=principal_id,
                                         role=role, permissions=["execute"] if principal_id == "alice" else [], created_at=1, updated_at=1))
    db.add(models.ObjectType(id="quote", project_id="desk", display_name="Quote", description="A quote", properties=SCHEMA,
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="clean_quote", project_id="clean", display_name="Quote", description="A quote",
                             properties=SCHEMA, created_at=1, updated_at=1))
    # Written straight to the table: these rows predate the rules, which is the case I3 is about.
    for object_id, properties in ROWS:
        db.add(models.ObjectInstance(id=object_id, project_id="desk", object_type_id="quote", properties=properties,
                                     created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="c1", project_id="clean", object_type_id="clean_quote",
                                 properties={"symbol": "AAPL", "sector": "Energy", "pe": 10, "note": "fine", "account": "ACC-1"}, created_at=1, updated_at=1))
    db.commit()

alice = production_auth.Principal("alice", "Alice", "alice@example.test", ["publisher"],
                                  ["view", "edit", "publish", "restore", "export", "execute"], organization_id="acme", project_ids=[])
carol = production_auth.Principal("carol", "Carol", "carol@example.test", ["editor"], ["view", "edit", "execute"],
                                  organization_id="other_org", project_ids=[])
active = [alice]
app.dependency_overrides[production_auth.current_principal] = lambda: active[0]

# --- I3 --------------------------------------------------------------------------------------

run = ok(client.post("/ontology/health/run", json={"project_id": "desk"}), "run health on the desk project")
by_code = {item["code"]: item for item in run["findings"]}
violation = by_code.get("VALUE_RULE_VIOLATION")
check(violation is not None, "stored values that break declared rules are found", sorted(by_code))
check(violation["count"] == 7, "pattern, max_length, enum, minimum, maximum and min_length: one failure each, and the sensitive pattern", violation)
masked = [sample for sample in violation["samples"] if sample["path"] == "account"]
check(masked and masked[0]["value"] == "***" and "SECRET" not in str(run), "a sensitive property's failing value is stored masked", masked)
for fragment in ("symbol (pattern): 1", "symbol (max_length): 1", "sector (enum): 1", "pe (minimum): 1", "pe (maximum): 1", "note (min_length): 1"):
    check(fragment in violation["detail"], f"the detail names {fragment}", violation["detail"])
check("retired" not in violation["detail"], "an archived property's rule is not enforced, as on write")
check({sample["focus_node"] for sample in violation["samples"]} == {"o1", "o2", "o3", "o4"}, "each sample names the failing object",
      violation["samples"])
check(by_code["REQUIRED_VALUE_MISSING"]["samples"][0] == {"focus_node": "o5", "path": "symbol", "value": None,
                                                         "component": "MinCountConstraintComponent",
                                                         "message": "'symbol' is required and has no value"},
      "a missing required value is a sh:minCount result", by_code["REQUIRED_VALUE_MISSING"])
check(by_code["RUNTIME_TYPE_MISMATCH"]["samples"][0]["component"] == "DatatypeConstraintComponent",
      "a value of the wrong type is a sh:datatype result, and is not also range-checked",
      by_code["RUNTIME_TYPE_MISMATCH"])
with SessionLocal() as db:
    write_errors = runtime.validate_object_properties(db.get(models.ObjectType, "quote"), ROWS[2][1], schema=SCHEMA)
check(len(write_errors) == 3, "the write path would refuse the same row for the same three rules", write_errors)

report = ok(client.get(f"/ontology/health/runs/{run['id']}/validation-report"), "the SHACL validation report")
check(report["@type"] == "sh:ValidationReport" and report["sh:conforms"] is False and report["failures"] == 9,
      "nine failures: seven value rules, one missing required value, one wrong type", {k: v for k, v in report.items() if k != "sh:result"})
components = sorted(result["sh:sourceConstraintComponent"]["@id"] for result in report["sh:result"])
check(components == sorted(["sh:PatternConstraintComponent", "sh:PatternConstraintComponent", "sh:MaxLengthConstraintComponent", "sh:InConstraintComponent",
                            "sh:MinInclusiveConstraintComponent", "sh:MaxInclusiveConstraintComponent",
                            "sh:MinLengthConstraintComponent", "sh:MinCountConstraintComponent",
                            "sh:DatatypeConstraintComponent"]),
      "each result names its SHACL constraint component", components)
first = report["sh:result"][0]
check(set(first) >= {"sh:focusNode", "sh:resultPath", "sh:sourceConstraintComponent", "sh:resultSeverity", "sh:resultMessage"},
      "each result carries the fields SHACL requires and names", first)

clean_run = ok(client.post("/ontology/health/run", json={"project_id": "clean"}), "run health on a clean project")
clean_report = ok(client.get(f"/ontology/health/runs/{clean_run['id']}/validation-report"), "its report")
check(clean_report["sh:conforms"] is True and clean_report["sh:result"] == [], "conforming data conforms", clean_report)
active[0] = carol
ok(client.get(f"/ontology/health/runs/{run['id']}/validation-report"), "another organization cannot read the report", 403)
active[0] = alice

# --- I4 --------------------------------------------------------------------------------------

GOOD = {
    "schema_version": 1, "package_id": "desk_pkg", "license": "MIT",
    "object_types": [{"id": "Order", "display_name": "Order", "description": "A trade order",
                      "properties": {"orderId": {"type": "string", "base_type": "string", "description": "Order id"},
                                     "qty": {"type": "integer", "base_type": "integer", "description": "Quantity"}},
                      "primary_key": "orderId"}],
    "link_types": [], "action_types": [], "dependencies": [],
}
with SessionLocal() as db:
    good = _validate_manifest(db, GOOD)
    check(good["status"] == "PASS" and good["pitfalls"]["summary"]["total"] == 0, "a sound manifest passes with no pitfalls", good)

    def fails(change, fragment, label):
        manifest = {**GOOD, **change}
        result = _validate_manifest(db, manifest)
        messages = " | ".join(issue["message"] for issue in result["issues"])
        check(result["status"] == "FAIL" and fragment in messages, label, messages)

    def with_property(spec, primary_key="orderId"):
        item = dict(GOOD["object_types"][0])
        item["properties"] = {**item["properties"], "extra": spec}
        item["primary_key"] = primary_key
        return {"object_types": [item]}

    fails(with_property({"type": "money"}), "Unknown base type 'money'", "an unknown base type is refused")
    fails(with_property({"type": "string", "pattern": "([A-Z"}), "not a valid regular expression", "an invalid pattern is refused")
    fails(with_property({"type": "number", "base_type": "double"}, primary_key="extra"), "cannot be a primary key",
          "a double cannot be a primary key")
    link = {"id": "dup", "display_name": "Dup", "source_object_type_id": "Order", "target_object_type_id": "Order", "cardinality": "MANY_TO_MANY"}
    fails({"link_types": [link, dict(link)]}, "Link type IDs must be unique", "duplicate link ids are refused")
    action = {"id": "fill", "display_name": "Fill", "parameters": {}, "rules": {}}
    fails({"action_types": [action, dict(action)]}, "Action type IDs must be unique", "duplicate action ids are refused")
    fails({"action_types": [{"id": "fill", "display_name": "Fill", "parameters": {},
                             "rules": {"object_mutations": [{"object_type_id": "Position", "object_id_param": "id"}]}}]},
          "does not contain", "a mutation aimed at a type the package lacks is refused")
    fails({"dependencies": [{"package_id": "desk_pkg", "version": "0.1.0"}]}, "cannot depend on itself", "a package naming itself is refused")

# Install points mutations at the installed type, and the installed action runs.
ok(client.post("/ontology-packages", json={"id": "orders", "organization_id": "acme", "owning_project_id": "desk",
                                           "display_name": "Orders"}), "create a package with an action", 201)
manifest = {**GOOD, "package_id": "orders", "action_types": [{
    "id": "placeOrder", "display_name": "Place order", "description": "Create an order",
    "parameters": {"orderId": {"type": "string", "required": True}, "qty": {"type": "integer", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "Order", "object_id_param": "orderId", "create_if_missing": True,
                                    "set": {"orderId": "$orderId", "qty": "$qty"}}]}}]}
version = ok(client.post("/ontology-packages/orders/versions", json={"version": "1.0.0", "manifest": manifest}), "add the version", 201)
check(version["validation"]["status"] == "PASS", "the action's mutation targets a type in the package", version["validation"])
ok(client.post("/ontology-packages/orders/versions/1.0.0/publish", json={"expected_checksum": version["checksum"]}), "publish")
ok(client.post("/ontology-packages/orders/versions/1.0.0/install", json={"target_project_id": "branch", "namespace": "ord"}),
   "install into another project", 201)
with SessionLocal() as db:
    installed = db.get(models.ActionType, "ord__placeOrder")
    check(installed.rules["object_mutations"][0]["object_type_id"] == "ord__Order",
          "the installed action's mutation names the installed type", installed.rules)
    created = runtime.apply_action_mutations(db, action_type=installed, parameters={"orderId": "A-1", "qty": 5}, actor="alice")
    db.commit()
    order = db.get(models.ObjectInstance, created[0])
    check(order is not None and order.project_id == "branch" and order.object_type_id == "ord__Order" and order.properties["qty"] == 5,
          "and running it writes an object of that type in the target project", created)

# --- I5 --------------------------------------------------------------------------------------

PITFALLED = {
    "package_id": "messy",
    "object_types": [
        {"id": "Customer", "display_name": "Customer", "description": "",
         "properties": {"customerId": {"type": "string"}, "full_name": {"type": "string"}, "segment": {"type": "string"},
                        "loose": {}}},
        {"id": "Client", "display_name": "Customer", "description": "Duplicate label", "properties": {"id": {"type": "string", "description": "Id"}}},
        {"id": "ProductAndService", "display_name": "Product and service", "description": "Two things", "properties": {}},
        {"id": "MiscItem", "display_name": "Misc item", "description": "Everything else", "properties": {}},
        {"id": "Date", "display_name": "Date", "description": "A calendar date", "properties": {}},
        {"id": "order_line", "display_name": "Order line", "description": "Line", "properties": {}},
    ],
    "link_types": [
        {"id": "isA", "display_name": "is a", "description": "", "source_object_type_id": "Client", "target_object_type_id": "Customer"},
        {"id": "lineOf", "display_name": "", "description": "", "source_object_type_id": "order_line", "target_object_type_id": "Customer"},
    ],
}
scan = ontology_pitfalls.scan(PITFALLED)
codes = {item["code"] for item in scan["pitfalls"]}
check(codes == {"P03", "P04", "P07", "P08", "P21", "P22", "P23", "P32", "P35", "P41"}, "each applicable pitfall is found", sorted(codes))
named = {(item["code"], item["subject"]) for item in scan["pitfalls"]}
for expected in (("P03", "isA"), ("P04", "MiscItem"), ("P07", "ProductAndService"), ("P21", "MiscItem"), ("P23", "Date"),
                 ("P32", "Client, Customer"), ("P35", "Customer.loose"), ("P08", "Customer"), ("P08", "lineOf")):
    check(expected in named, f"{expected[0]} names {expected[1]}", sorted(named))
check(("P04", "Customer") not in named and ("P04", "order_line") not in named, "a linked type is not unconnected")
p22 = [item for item in scan["pitfalls"] if item["code"] == "P22"]
check(any(item["subject"] == "properties" and item["conventions"] == {"camel": 1, "snake": 1} for item in p22),
      "mixed property conventions are counted, single words excluded", p22)
check(scan["summary"] == {"critical": 1, "important": 3, "minor": scan["summary"]["minor"], "total": len(scan["pitfalls"])},
      "importance comes from the catalogue: P03 critical; P23, P35, P41 important", scan["summary"])
check(all(item["name"] == ontology_pitfalls.PITFALLS[item["code"]]["name"] for item in scan["pitfalls"]),
      "each finding carries its catalogue name")
check(ontology_pitfalls.words("ProductAndService") == ["product", "and", "service"]
      and ontology_pitfalls.words("HTTPServer_url") == ["http", "server", "url"], "identifiers split into words")

with SessionLocal() as db:
    db.add_all([models.ObjectType(id="misc_stuff", project_id="desk", display_name="Misc stuff", description=None,
                                  properties={"x": {"type": "string"}}, created_at=1, updated_at=1)])
    db.commit()
pitfalls = ok(client.get("/ontology/pitfalls?project_id=desk"), "the project pitfall report")
check(pitfalls["project_id"] == "desk" and "P41" not in pitfalls["checked"]
      and {("P21", "misc_stuff"), ("P04", "misc_stuff")} <= {(item["code"], item["subject"]) for item in pitfalls["pitfalls"]},
      "a project is scanned as it stands, without the package-only license check", pitfalls)
active[0] = carol
ok(client.get("/ontology/pitfalls?project_id=desk"), "another organization cannot scan the project", 403)

print(f"ontology quality: {passed} checks passed")
