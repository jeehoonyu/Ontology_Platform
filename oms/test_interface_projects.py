"""Interfaces may belong to a project (decision D2 of PLAN_MIDTERM_2026-12-24).

An interface with no `project_id` is shared by every project, as every interface was. One
created with a project is that project's own: only callers who may view the project see or
use it, only its types implement it, and a shared interface cannot extend it.

  python oms/test_interface_projects.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'interface_projects.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import production_auth  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


check(client.post("/tenancy/organizations", json={"id": "iface-org", "display_name": "Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "iface-org", "display_name": project_id}),
          project_id, 201)
alpha = production_auth.Principal("alpha-admin", "Alpha", None, ["administrator"], ["*"], organization_id="iface-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-admin", "Beta", None, ["administrator"], ["*"], organization_id="iface-org", project_ids=["beta"])


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


def ids(response):
    return sorted(item["id"] for item in response)


use(alpha)
shared = check(client.post("/interfaces", json={"id": "Located", "display_name": "Located",
                                                 "properties": {"lat": {"base_type": "double"}}}), "a shared interface")
truth(shared["project_id"] is None, "no project means shared", shared)
own = check(client.post("/interfaces", json={"id": "AlphaAsset", "display_name": "Alpha asset", "project_id": "alpha",
                                              "extends": ["Located"], "properties": {"tag": {"base_type": "string", "required": True}}}),
            "alpha's own interface, extending a shared one")
truth(own["project_id"] == "alpha", "it belongs to alpha", own)
check(client.post("/interfaces", json={"id": "BetaThing", "display_name": "x", "project_id": "beta"}), "alpha cannot make beta's", 403)
check(client.post("/interfaces", json={"id": "Wider", "display_name": "x", "extends": ["AlphaAsset"]}),
      "a shared interface cannot extend a project's own", 422)
check(client.post("/object-types", json={"id": "pump", "project_id": "alpha", "display_name": "Pump",
                                          "properties": {"tag": {"type": "string"}, "lat": {"type": "number"}}}), "alpha type")

use(beta)
check(client.post("/interfaces", json={"id": "BetaAsset", "display_name": "Beta asset", "project_id": "beta"}), "beta's own")
check(client.post("/interfaces", json={"id": "BetaWide", "display_name": "x", "project_id": "beta", "extends": ["AlphaAsset"]}),
      "beta cannot extend alpha's own", 403)
truth(ids(check(client.get("/interfaces"), "beta lists")) == ["BetaAsset", "Located"], "beta sees the shared one and its own")
check(client.get("/interfaces/AlphaAsset"), "beta cannot read alpha's", 403)
check(client.get("/interfaces/AlphaAsset/all-properties"), "nor its properties", 403)
check(client.get("/interfaces/AlphaAsset/actions"), "nor its actions", 403)
check(client.post("/object-types", json={"id": "valve", "project_id": "beta", "display_name": "Valve",
                                          "properties": {"tag": {"type": "string"}, "lat": {"type": "number"}}}), "beta type")
check(client.post("/object-types/valve/implement-interface", json={"interface_id": "Located", "property_mappings": {"lat": "lat"}}), "beta implements the shared one")

use(alpha)
truth(ids(check(client.get("/interfaces"), "alpha lists")) == ["AlphaAsset", "Located"], "alpha sees the shared one and its own")
truth(ids(check(client.get("/interfaces", params={"project_id": "alpha"}), "alpha lists alpha")) == ["AlphaAsset", "Located"],
      "a project's list is the shared ones and its own")
check(client.get("/interfaces", params={"project_id": "beta"}), "alpha cannot list beta's", 403)
properties = check(client.get("/interfaces/AlphaAsset/all-properties"), "alpha reads its own")
truth(set(properties["properties"]) == {"lat", "tag"}, "with what it extends", properties)
check(client.post("/object-types/pump/implement-interface", json={"interface_id": "AlphaAsset", "property_mappings": {"tag": "tag", "lat": "lat"}}), "alpha's type implements alpha's")

# A star principal (every project) sees every interface, and a project's own still serves only that project.
app.dependency_overrides.clear()
truth(ids(check(client.get("/interfaces"), "everyone lists")) == ["AlphaAsset", "BetaAsset", "Located"], "a star principal sees all")
check(client.post("/object-types/valve/implement-interface", json={"interface_id": "AlphaAsset", "property_mappings": {"tag": "tag", "lat": "lat"}}),
      "beta's type cannot implement alpha's own", 422)
check(client.post("/interfaces/BetaAsset/link-type-constraints", json={"api_name": "near", "target_kind": "interface",
                                                                        "target_id": "AlphaAsset", "cardinality": "MANY"}),
      "nor may beta's interface link to alpha's", 422)

print(f"test_interface_projects: {passed} checks passed")
