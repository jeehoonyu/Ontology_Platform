"""What changed between two package versions, and whether it breaks (I23).

PLAN_MIDTERM_2026-12-24 P2. Each kind of change is classified the same way the platform
treats stored data and writes: a change that can make a valid object invalid, refuse a write
that was accepted, or remove something a caller names is breaking. Publish refuses a
breaking change that keeps a major version at or above 1, as semantic versioning asks,
unless the publisher says so.

  python oms/test_package_version_diff.py
"""
import copy
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'package_version_diff.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import ontology_package_diff as pd, production_auth  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


BASE = {"schema_version": 1, "package_id": "fleet", "object_types": [
    {"id": "Truck", "display_name": "Truck", "description": "A delivery truck", "primary_key": "plate", "title_key": "plate",
     "properties": {"plate": {"type": "string", "base_type": "string", "required": True, "pattern": "^[A-Z0-9]+$"},
                    "capacity": {"type": "number", "base_type": "double", "required": False, "minimum": 0, "maximum": 40},
                    "status": {"type": "string", "base_type": "string", "required": False, "enum": ["idle", "busy"]},
                    "note": {"type": "string", "base_type": "string", "required": True, "max_length": 200}}},
    {"id": "Depot", "display_name": "Depot", "description": "A depot", "primary_key": "code",
     "properties": {"code": {"type": "string", "base_type": "string", "required": True}}}],
    "link_types": [{"id": "basedAt", "display_name": "Based at", "source_object_type_id": "Truck", "target_object_type_id": "Depot",
                    "cardinality": "MANY_TO_MANY"}],
    "action_types": [{"id": "dispatch", "display_name": "Dispatch", "description": "Send a truck out",
                      "parameters": {"truck": {"type": "string", "required": True}},
                      "rules": {"object_mutations": [{"object_type_id": "Truck", "operation": "update", "properties": {"status": "busy"}}]}}]}


def changed(edit):
    after = copy.deepcopy(BASE)
    edit(after)
    return pd.diff_manifests(BASE, after)


def truck(manifest):
    return manifest["object_types"][0]["properties"]


def kinds(result):
    return [(item["kind"], item["breaking"]) for item in result["changes"]]


# --- 1. Classification, kind by kind -----------------------------------------------------------------

check(pd.diff_manifests(BASE, copy.deepcopy(BASE)) == {"changes": [], "breaking": False, "summary": {"changes": 0, "breaking": 0}},
      "the same manifest has no changes")
cases = [
    (lambda m: truck(m).update(year={"type": "integer", "base_type": "integer", "required": False}), [("property_added", False)],
     "an optional property is additive"),
    (lambda m: truck(m).update(year={"type": "integer", "base_type": "integer", "required": True}), [("property_added", True)],
     "a required property breaks stored objects and writes without it"),
    (lambda m: truck(m).pop("note"), [("property_removed", True)], "a removed property breaks"),
    (lambda m: truck(m)["capacity"].update(base_type="integer", type="integer"), [("property_type_changed", True)], "a changed base type breaks"),
    (lambda m: truck(m)["status"].update(required=True), [("property_required_changed", True)], "required where it was optional breaks"),
    (lambda m: truck(m)["note"].update(required=False), [("property_required_changed", False)], "optional where it was required does not"),
    (lambda m: truck(m)["capacity"].update(maximum=30), [("rule_changed", True)], "a lower maximum breaks"),
    (lambda m: truck(m)["capacity"].update(maximum=50), [("rule_changed", False)], "a higher maximum does not"),
    (lambda m: truck(m)["capacity"].update(minimum=5), [("rule_changed", True)], "a higher minimum breaks"),
    (lambda m: truck(m)["capacity"].pop("minimum"), [("rule_removed", False)], "a removed rule does not"),
    (lambda m: truck(m)["note"].update(min_length=3), [("rule_added", True)], "a new rule breaks"),
    (lambda m: truck(m)["note"].update(max_length=100), [("rule_changed", True)], "a shorter max length breaks"),
    (lambda m: truck(m)["plate"].update(pattern="^[A-Z]+$"), [("rule_changed", True)], "a changed pattern breaks"),
    (lambda m: truck(m)["plate"].pop("pattern"), [("rule_removed", False)], "a removed pattern does not"),
    (lambda m: truck(m)["status"].update(enum=["idle", "busy", "repair"]), [("enum_changed", False)], "a new enum value does not"),
    (lambda m: truck(m)["status"].update(enum=["idle"]), [("enum_changed", True)], "a removed enum value breaks"),
    (lambda m: m["object_types"][0].update(primary_key="note"), [("primary_key_changed", True)], "a new key breaks"),
    (lambda m: m["object_types"][0].update(description="A lorry"), [("description_changed", False)], "a new description does not"),
    (lambda m: m["object_types"].append({"id": "Driver", "display_name": "Driver", "properties": {}}), [("object_type_added", False)],
     "a new type does not"),
    (lambda m: m["object_types"].pop(1) and m["link_types"].clear(), [("object_type_removed", True), ("link_type_removed", True)],
     "a removed type breaks, and so does its link"),
    (lambda m: m["link_types"][0].update(cardinality="MANY_TO_ONE"), [("cardinality_changed", True)],
     "one depot per truck where there were many breaks"),
    (lambda m: m["link_types"][0].update(cardinality="MANY_TO_MANY") or m["link_types"][0].update(target_object_type_id="Truck"),
     [("link_end_changed", True)], "a link with a new end breaks"),
    (lambda m: m["action_types"][0]["parameters"].update(urgent={"type": "boolean"}), [("parameter_added", False)],
     "an optional parameter does not"),
    (lambda m: m["action_types"][0]["parameters"].pop("truck"), [("parameter_removed", True)], "a removed parameter breaks"),
    (lambda m: m["action_types"][0]["rules"]["object_mutations"][0]["properties"].update(status="idle"), [("action_rules_changed", False)],
     "what the action changes is listed, not breaking"),
    (lambda m: m.update(dependencies=[{"package_id": "depots", "version": "1.0.0"}]), [("dependency_changed", True)],
     "a new dependency must be installed first, so it breaks"),
]
for edit, expected, label in cases:
    result = changed(edit)
    check(kinds(result) == expected, f"I23: {label}", kinds(result))
    check(result["breaking"] == any(breaking for _, breaking in expected), f"{label}: the verdict follows", result)

check(pd.required_bump("1.2.0", "1.3.0", True) is not None and "2.0.0" in pd.required_bump("1.2.0", "1.3.0", True),
      "a breaking change on 1.x needs 2.0.0")
check(pd.required_bump("1.2.0", "2.0.0", True) is None, "a new major is fine")
check(pd.required_bump("0.2.0", "0.3.0", True) is None, "below 1.0.0 anything may change")
check(pd.required_bump("1.2.0", "1.3.0", False) is None, "an additive change keeps the major")
check(pd.required_bump("v1", "v2", True) is None, "versions that are not semantic versions are not judged")

# --- 2. Over HTTP ------------------------------------------------------------------------------------

client = TestClient(app)
ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
dana = production_auth.Principal("dana", "Dana", "dana@example.test", ["administrator"],
                                 ["view", "edit", "execute", "publish", "deploy", "export", "restore", "administer"],
                                 organization_id="acme", project_ids=[])
active = [dana]
app.dependency_overrides[production_auth.current_principal] = lambda: active[0]
ok(client.post("/tenancy/projects", json={"id": "models", "organization_id": "acme", "display_name": "Models"}), "create project", 201)
ok(client.post("/ontology-packages", json={"id": "fleet", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Fleet"}), "create package", 201)


def publish(version, manifest, expect=200, **extra):
    created = ok(client.post("/ontology-packages/fleet/versions", json={"version": version, "manifest": manifest}), f"create {version}", 201)
    return ok(client.post(f"/ontology-packages/fleet/versions/{version}/publish",
                          json={"expected_checksum": created["checksum"], **extra}), f"publish {version}", expect)


first = publish("1.0.0", BASE)
check(first["validation"]["compared_with"] is None, "the first version is compared with nothing", first["validation"])
additive = copy.deepcopy(BASE)
truck(additive)["year"] = {"type": "integer", "base_type": "integer", "required": False}
second = publish("1.1.0", additive)
check(second["validation"]["compared_with"] == "1.0.0" and second["validation"]["breaking"] is False,
      "an additive 1.1.0 publishes, compared with 1.0.0", second["validation"])
breaking = copy.deepcopy(additive)
truck(breaking).pop("note")
refused = publish("1.2.0", breaking, expect=409)
check(refused["detail"]["compared_with"] == "1.1.0" and [item["kind"] for item in refused["detail"]["breaking_changes"]] == ["property_removed"]
      and "2.0.0" in refused["detail"]["message"],
      "I23: a breaking 1.2.0 is refused, naming the change and the version it needs", refused["detail"])
forced = ok(client.post("/ontology-packages/fleet/versions/1.2.0/publish", json={"allow_breaking": True}), "unless the publisher says so")
check(forced["validation"]["breaking"] is True, "and the version records that it breaks", forced["validation"])
created = ok(client.post("/ontology-packages/fleet/versions", json={"version": "2.0.0", "manifest": breaking}), "create 2.0.0", 201)
check(ok(client.post("/ontology-packages/fleet/versions/2.0.0/publish", json={}), "publish 2.0.0").get("status") == "PUBLISHED",
      "the same change as 2.0.0 publishes")
diff = ok(client.get("/ontology-packages/fleet/versions/1.0.0/diff/2.0.0"), "diff two versions")
check(diff["from"] == "1.0.0" and diff["to"] == "2.0.0" and diff["breaking"] is True and diff["version_problem"] is None
      and {item["kind"] for item in diff["changes"]} == {"property_added", "property_removed"},
      "the diff lists what changed between any two versions", diff)
check(ok(client.get("/ontology-packages/fleet/versions/1.0.0/diff/1.1.0"), "diff an additive pair")["breaking"] is False,
      "an additive pair is not breaking")
check("2.0.0" in ok(client.get("/ontology-packages/fleet/versions/1.1.0/diff/1.2.0"), "diff the forced pair")["version_problem"],
      "and the forced pair still says which version it should have been")
ok(client.get("/ontology-packages/fleet/versions/1.0.0/diff/9.9.9"), "a missing version is a 404", 404)
outsider = production_auth.Principal("olga", "Olga", "olga@example.test", ["viewer"], ["view"], organization_id="other", project_ids=[])
active[0] = outsider
ok(client.get("/ontology-packages/fleet/versions/1.0.0/diff/2.0.0"), "someone outside the owning project cannot read the diff", 403)
active[0] = dana

print(f"package version diff: {passed} checks passed")
