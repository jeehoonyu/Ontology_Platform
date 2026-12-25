"""Shared property types and reliability snapshots record their project (C1, PLAN_AIP_ROUND_2026-12-25).

A shared property type with no `project_id` is shared by every project, as every one was. One
created with a project is that project's own: only callers who may view the project see it,
and it applies only to that project's types. A reliability summary asked for one project
counts that project and records it on its snapshot.

  python oms/test_spt_projects.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'spt_projects.db')}"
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


check(client.post("/tenancy/organizations", json={"id": "spt-org", "display_name": "Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "spt-org", "display_name": project_id}),
          project_id, 201)
alpha = production_auth.Principal("alpha-admin", "Alpha", None, ["administrator"], ["*"], organization_id="spt-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-admin", "Beta", None, ["administrator"], ["*"], organization_id="spt-org", project_ids=["beta"])


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal



def ids(response):
    return sorted(item["id"] for item in response)


use(alpha)
shared = check(client.post("/shared-property-types", json={"id": "iso_code", "display_name": "ISO code", "base_type": "string"}),
               "a shared property type")
truth(shared["project_id"] is None, "no project means shared", shared)
own = check(client.post("/shared-property-types", json={"id": "alpha_tag", "display_name": "Alpha tag", "base_type": "string",
                                                         "project_id": "alpha"}), "alpha's own property type")
truth(own["project_id"] == "alpha", "it belongs to alpha", own)
check(client.post("/shared-property-types", json={"id": "beta_tag", "display_name": "x", "base_type": "string",
                                                   "project_id": "beta"}), "alpha cannot make beta's", 403)
check(client.post("/shared-property-types", json={"id": "alpha_tag", "display_name": "x", "base_type": "string"}),
      "a taken id is refused", 400)
check(client.post("/object-types", json={"id": "pump", "project_id": "alpha", "display_name": "Pump",
                                          "properties": {"tag": {"type": "string"}, "code": {"type": "string"}}}), "alpha type")
check(client.post("/shared-property-types/alpha_tag/apply", json={"object_type_id": "pump", "property_name": "tag"}),
      "alpha applies its own to its type")
check(client.post("/shared-property-types/iso_code/apply", json={"object_type_id": "pump", "property_name": "code"}),
      "alpha applies a shared one to its type")
truth(ids(check(client.get("/shared-property-types"), "alpha lists")) == ["alpha_tag", "iso_code"], "alpha sees its own and the shared")

use(beta)
check(client.post("/object-types", json={"id": "valve", "project_id": "beta", "display_name": "Valve",
                                          "properties": {"tag": {"type": "string"}}}), "beta type")
truth(ids(check(client.get("/shared-property-types"), "beta lists")) == ["iso_code"], "beta sees only the shared one")
check(client.get("/shared-property-types?project_id=alpha"), "beta cannot name alpha", 403)
check(client.post("/shared-property-types/alpha_tag/apply", json={"object_type_id": "valve", "property_name": "tag"}),
      "beta cannot apply alpha's", 403)
check(client.get("/shared-property-types/alpha_tag/consumers"), "beta cannot list alpha's consumers", 403)
check(client.post("/shared-property-types/alpha_tag/detach", json={"object_type_id": "valve", "property_name": "tag"}),
      "beta cannot detach alpha's", 403)

# An administrator over both projects who applies alpha's property type to beta's type is refused:
# a project's own property type serves only that project.
both = production_auth.Principal("both-admin", "Both", None, ["administrator"], ["*"], organization_id="spt-org",
                                 project_ids=["alpha", "beta"])
use(both)
check(client.post("/shared-property-types/alpha_tag/apply", json={"object_type_id": "valve", "property_name": "tag"}),
      "alpha's own cannot be applied to beta's type", 422)
check(client.post("/shared-property-types/iso_code/apply", json={"object_type_id": "valve", "property_name": "tag"}),
      "the shared one applies to beta's type")

# Reliability summary: one project, recorded on its snapshot.
from app.database import SessionLocal  # noqa: E402
from app.reliability_ops import ReliabilitySnapshot  # noqa: E402

use(alpha)
summary = check(client.get("/reliability/summary?project_id=alpha"), "alpha's summary of alpha")
check(client.get("/reliability/summary?project_id=beta"), "alpha cannot summarize beta", 403)
check(client.get("/reliability/summary"), "alpha's summary across its projects")
with SessionLocal() as db:
    snapshots = db.query(ReliabilitySnapshot).order_by(ReliabilitySnapshot.created_at, ReliabilitySnapshot.id).all()
    named = [s for s in snapshots if s.project_id == "alpha"]
    across = [s for s in snapshots if s.project_id is None]
    truth(len(named) == 1 and named[0].metrics.get("projects") == ["alpha"], "the named summary records alpha",
          [(s.project_id, s.metrics) for s in snapshots])
    truth(len(across) == 1 and across[0].metrics.get("projects") == ["alpha"],
          "the summary across projects lists the projects it counted", [(s.project_id, s.metrics) for s in snapshots])

app.dependency_overrides.clear()
print(f"Shared property type and snapshot projects verified: {passed} checks passed.")
