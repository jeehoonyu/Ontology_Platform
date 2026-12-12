"""DevOps products belong to projects, and installations to the project they land in.

A product had no project and no route named a caller. Anyone holding `deploy` listed every
tenant's products, added releases, inputs and outputs to them, installed them into any
project, and read, upgraded, locked and uninstalled every other tenant's installations; an
install's input mapping told the caller whether a dataset id existed in any project, and
deriving a product's inputs walked every tenant's pipeline lineage. A product now carries
`project_id` (its publishing project); releases, requirements, ports and snapshots reach it
through the product, and an installation belongs to its `target_project`. A product made
before that has none and is reachable only by a principal who holds every project until it
is assigned (migration 0057).

Run from the repository root:  python oms/test_product_project_scope.py
"""
import os
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'product_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import marketplace, models, models_action, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ORG = "market-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
# The marketplace router asks for `deploy` before any route runs; the project checks come after.
alpha = production_auth.Principal("alpha-deployer", "Alpha", None, ["administrator"], ["view", "edit", "deploy"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view", "deploy"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-deployer", "Beta", None, ["administrator"], ["view", "edit", "deploy"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Market Org"}), "organization", 201)
for project in ("alpha", "beta", "gamma"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)


def _now():
    return int(time.time())


with SessionLocal() as db:
    for asset_id, project in (("alpha_raw", "alpha"), ("alpha_out", "alpha"),
                              ("beta_raw", "beta"), ("beta_secret", "beta")):
        db.add(models.DataAsset(id=asset_id, project_id=project, display_name=asset_id, kind="dataset",
                                asset_schema={}, records=[], created_at=_now(), updated_at=_now()))
    db.flush()
    # alpha's output comes from alpha_raw; a beta pipeline also claims to produce alpha_out
    # from a beta dataset. Deriving alpha's inputs must name only alpha's lineage.
    db.add(models.PipelineDefinition(id="alpha-pipe", project_id="alpha", display_name="alpha", mode="batch",
                                     input_asset_id="alpha_raw", output_asset_id="alpha_out", steps=[],
                                     created_at=_now(), updated_at=_now()))
    db.add(models.PipelineDefinition(id="beta-pipe", project_id="beta", display_name="beta", mode="batch",
                                     input_asset_id="beta_secret", output_asset_id="alpha_out", steps=[],
                                     created_at=_now(), updated_at=_now()))
    db.commit()

# --- Publishing -------------------------------------------------------------------------------
use(alpha)
made = check(client.post("/devops/products", json={"id": "alpha-app", "project_id": "alpha",
                                                   "display_name": "Alpha app",
                                                   "resources": [{"kind": "object_type", "id": "Pump"}]}),
             "alpha publishes a product in alpha")
truth(made["project_id"] == "alpha", "the product records its project", made)
check(client.post("/devops/products", json={"id": "sneak", "project_id": "beta", "display_name": "S"}),
      "alpha cannot publish into beta", 403)
alpha_release = check(client.post("/devops/products/alpha-app/releases", json={"version": "1.0.0", "actor": "someone-else"}),
                      "alpha releases its product")
check(client.post("/devops/products/alpha-app/requirements", json={"key": "raw", "kind": "dataset"}),
      "alpha declares a required input", 201)

use(beta)
check(client.post("/devops/products", json={"id": "beta-app", "project_id": "beta", "display_name": "Beta app"}),
      "beta publishes its product")
beta_release = check(client.post("/devops/products/beta-app/releases", json={"version": "2.0.0"}), "beta releases")

with SessionLocal() as db:
    db.add(marketplace.DevopsProduct(id="legacy-app", display_name="Legacy", resources=[], publisher="system",
                                     mode="bootstrap", created_at=1))
    db.commit()

# --- Beta's products stay out of alpha's reach ----------------------------------------------------
use(alpha)
listed = {row["id"] for row in check(client.get("/devops/products"), "alpha lists products")}
truth(listed == {"alpha-app"}, "alpha lists only alpha's product, not beta's or the unassigned one", listed)
catalog = {row["id"] for row in check(client.get("/marketplace"), "alpha browses the marketplace")}
truth(catalog == {"alpha-app"}, "the marketplace shows alpha only alpha's product", catalog)
check(client.get("/devops/products/beta-app"), "alpha cannot read beta's product", 403)
check(client.get("/devops/products/legacy-app"), "alpha cannot read the unassigned product", 403)
check(client.get("/devops/products/missing"), "a missing product is 404", 404)
check(client.post("/devops/products/beta-app/releases", json={"version": "9.9.9"}),
      "alpha cannot release beta's product", 403)
check(client.post("/devops/products/beta-app/requirements", json={"key": "k"}), "alpha cannot add beta's requirement", 403)
check(client.get("/devops/products/beta-app/requirements"), "alpha cannot list beta's requirements", 403)
check(client.post("/devops/products/beta-app/outputs", json={"resource_id": "x"}), "alpha cannot add beta's output", 403)
check(client.post("/devops/products/beta-app/inputs", json={"resource_id": "x"}), "alpha cannot add beta's input", 403)
check(client.get("/devops/products/beta-app/ports"), "alpha cannot list beta's ports", 403)
check(client.post("/devops/products/beta-app/derive-inputs"), "alpha cannot derive beta's inputs", 403)
check(client.post("/devops/products/beta-app/inputs/x/promote"), "alpha cannot promote beta's input", 403)
check(client.post(f"/devops/products/beta-app/releases/{beta_release['id']}/snapshot"),
      "alpha cannot snapshot beta's release", 403)
check(client.post("/marketplace/beta-app/validate-install", json={"input_mappings": {}}),
      "alpha cannot validate an install of beta's product", 403)
check(client.post("/marketplace/beta-app/install", json={"target_project": "alpha"}),
      "alpha cannot install beta's product", 403)
check(client.post("/marketplace/beta-app/install-resolved", json={"target_project": "alpha"}),
      "alpha cannot install beta's product through install-resolved", 403)
check(client.post(f"/devops/products/alpha-app/releases/{beta_release['id']}/snapshot"),
      "alpha cannot snapshot beta's release through its own product", 404)

# --- Input mappings resolve only to resources the installer sees ----------------------------------
validated = check(client.post("/marketplace/alpha-app/validate-install", json={"input_mappings": {"raw": "beta_raw"}}),
                  "alpha validates a mapping to beta's dataset")
truth(not validated["valid"] and [row["mapped_to"] for row in validated["unresolved_inputs"]] == ["beta_raw"],
      "beta's dataset reads as unresolved, as a missing one does", validated)
missing = check(client.post("/marketplace/alpha-app/validate-install", json={"input_mappings": {"raw": "no_such"}}),
                "alpha validates a mapping to a missing dataset")
truth(missing["unresolved_inputs"][0]["exists"] is False and validated["unresolved_inputs"][0]["exists"] is False,
      "a foreign dataset and a missing one give the same answer", (validated, missing))
check(client.post("/marketplace/alpha-app/install", json={"target_project": "alpha", "input_mappings": {"raw": "beta_raw"}}),
      "alpha cannot install with an input mapped to beta's dataset", 422)

# --- Installing -----------------------------------------------------------------------------------
check(client.post("/marketplace/alpha-app/install", json={"target_project": "beta", "input_mappings": {"raw": "alpha_raw"}}),
      "alpha cannot install into beta", 403)
check(client.post("/marketplace/alpha-app/install", json={"target_project": "alp", "suffix": "ha2",
                                                          "input_mappings": {"raw": "alpha_raw"}}),
      "the suffix is part of the target alpha must edit", 403)
check(client.post("/marketplace/alpha-app/install-resolved", json={"target_project": "beta",
                                                                   "input_mappings": {"raw": "alpha_raw"}}),
      "alpha cannot install-resolve into beta", 403)
installed = check(client.post("/marketplace/alpha-app/install", json={"target_project": "alpha", "actor": "forged",
                                                                      "input_mappings": {"raw": "alpha_raw"}}),
                  "alpha installs its product into alpha")
truth(installed["target_project"] == "alpha", "the installation lands in alpha", installed)
resolved = check(client.post("/marketplace/alpha-app/install-resolved", json={"target_project": "alpha",
                                                                              "input_mappings": {"raw": "alpha_raw"}}),
                 "alpha install-resolves into alpha", 201)

# A principal who edits alpha and only views beta may install beta's product into alpha (it
# views the product and edits the target) but not release it or install into beta.
crosser = production_auth.Principal("crosser", "Crosser", None, ["administrator"], ["view", "edit", "deploy"],
                                    organization_id=ORG, project_ids=["alpha"])
use(admin)
check(client.put("/tenancy/projects/beta/members/crosser", json={"principal_id": "crosser", "role": "viewer"}),
      "the crosser joins beta as a viewer")
use(crosser)
check(client.get("/devops/products/beta-app"), "a viewer of beta reads beta's product")
check(client.post("/devops/products/beta-app/releases", json={"version": "3.0.0"}),
      "a viewer of beta still cannot release beta's product", 403)
cross = check(client.post("/marketplace/beta-app/install", json={"target_project": "alpha"}),
              "a viewer of beta installs beta's product into alpha, which it edits")
check(client.post("/marketplace/beta-app/install", json={"target_project": "beta"}),
      "a viewer of beta cannot install into beta", 403)

use(beta)
beta_install = check(client.post("/marketplace/beta-app/install", json={"target_project": "beta"}), "beta installs into beta")

# --- Installations belong to their target project --------------------------------------------------
use(alpha)
mine = {row["id"] for row in check(client.get("/installations"), "alpha lists installations")}
truth(mine == {installed["id"], resolved["installation_id"], cross["id"]},
      "alpha lists the installations in alpha, including the one of beta's product", mine)
by_product = {row["id"] for row in check(client.get("/installations", params={"product_id": "beta-app"}),
                                         "alpha lists installations of beta's product")}
truth(by_product == {cross["id"]}, "filtering by beta's product shows only the copy in alpha", by_product)
check(client.get(f"/installations/{beta_install['id']}"), "alpha cannot read beta's installation", 403)
check(client.get("/installations/missing"), "a missing installation is 404", 404)
for path, body in (("upgrade", {"release_id": beta_release["id"]}), ("lock", {}), ("unlock", {}),
                   ("auto-upgrade", {"auto_upgrade": False}), ("release-channel", {"release_channel": "test"})):
    check(client.post(f"/installations/{beta_install['id']}/{path}", json=body), f"alpha cannot {path} beta's installation", 403)
check(client.request("DELETE", f"/installations/{beta_install['id']}", json={"confirm": True}),
      "alpha cannot uninstall beta's installation", 403)

use(alpha_viewer)
check(client.get(f"/installations/{installed['id']}"), "a viewer of alpha reads alpha's installation")
check(client.post(f"/installations/{installed['id']}/unlock", json={}), "a viewer of alpha cannot unlock it", 403)
check(client.post("/marketplace/alpha-app/install", json={"target_project": "alpha", "input_mappings": {"raw": "alpha_raw"}}),
      "a viewer of alpha cannot install into alpha", 403)
check(client.get("/devops/products/alpha-app/ports"), "a viewer of alpha lists alpha's ports")
check(client.post("/devops/products/alpha-app/outputs", json={"resource_id": "alpha_out"}),
      "a viewer of alpha cannot add an output", 403)

use(alpha)
check(client.post(f"/installations/{installed['id']}/unlock", json={"actor": "forged"}), "alpha unlocks its installation")
upgraded = check(client.post(f"/installations/{installed['id']}/upgrade", json={"release_id": alpha_release["id"]}),
                 "alpha upgrades its installation")
truth(upgraded["release_id"] == alpha_release["id"], "the upgrade took", upgraded)

# --- Deriving inputs reads only the product's project -----------------------------------------------
check(client.post("/devops/products/alpha-app/outputs", json={"kind": "dataset", "resource_id": "alpha_out"}),
      "alpha declares an output", 201)
derived = check(client.post("/devops/products/alpha-app/derive-inputs"), "alpha derives its inputs", 201)
names = {row["resource_id"] for row in derived["derived_inputs"]}
truth(names == {"alpha_raw"}, "derivation follows alpha's pipeline, not beta's into a beta dataset", names)

# --- Upgrade diff reads only snapshots of products the caller views ---------------------------------
check(client.post(f"/devops/products/alpha-app/releases/{alpha_release['id']}/snapshot"), "alpha snapshots its release", 201)
use(beta)
check(client.post(f"/devops/products/beta-app/releases/{beta_release['id']}/snapshot"), "beta snapshots its release", 201)
use(alpha)
check(client.post("/marketplace/upgrade-diff", json={"from_release_id": alpha_release["id"],
                                                     "to_release_id": beta_release["id"]}),
      "alpha cannot diff against beta's snapshot", 403)
use(beta)
check(client.post("/marketplace/upgrade-diff", json={"from_release_id": beta_release["id"],
                                                     "to_release_id": beta_release["id"]}),
      "beta diffs its own snapshots")

# --- The unassigned product: every-project principals only, until assigned --------------------------
use(admin)
check(client.get("/devops/products/legacy-app"), "a principal holding every project reads the unassigned product")
use(alpha)
check(client.post("/devops/products/legacy-app/project", json={"project_id": "alpha"}),
      "alpha cannot claim the unassigned product", 403)
check(client.post("/devops/products/alpha-app/project", json={"project_id": "beta"}),
      "alpha cannot move its product into beta", 403)
check(client.post("/devops/products/alpha-app/project", json={"project_id": "bad id"}), "a malformed project is refused", 422)
use(admin)
moved = check(client.post("/devops/products/legacy-app/project", json={"project_id": "gamma"}), "the admin assigns it to gamma")
truth(moved["project_id"] == "gamma", "the product now belongs to gamma", moved)
use(alpha)
check(client.get("/devops/products/legacy-app"), "alpha still cannot read it in gamma", 403)

# --- Audit records the caller, not the body ---------------------------------------------------------
with SessionLocal() as db:
    rows = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type.like("marketplace.%")).all()
    actors = {row.actor for row in rows}
    truth("forged" not in actors and "someone-else" not in actors, "no audit row names a body-supplied actor", actors)
    by_event = {(row.event_type, row.subject_id): row for row in rows}
    truth(by_event[("marketplace.release.created", alpha_release["id"])].actor == "alpha-deployer",
          "the release audit names alpha", by_event.get(("marketplace.release.created", alpha_release["id"])))
    truth(by_event[("marketplace.product.installed", installed["id"])].actor == "alpha-deployer",
          "the install audit names alpha")
    assigned = by_event[("marketplace.product.project_assigned", "legacy-app")]
    truth(assigned.actor == "platform-admin" and assigned.payload == {"from": None, "to": "gamma", "project_id": "gamma"},
          "the assignment audit names the admin and both projects", assigned.payload)

app.dependency_overrides.clear()
print(f"Product project scope verified: {passed} checks passed.")
