"""Legacy pipeline steps stay inside the pipeline's project.

`POST /pipelines` checked that the input and output datasets belong to the pipeline's
project, but not what its steps name. A join or union step read another project's dataset
into this project's output, and `map_to_ontology` / `link_objects` wrote objects and links
into another project's types. Pipeline Builder already refused the same references.
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pipeline_steps.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.runtime import execute_pipeline_steps, pipeline_step_reference_errors  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "steps-org", "display_name": "Steps Org"}), "org", 201)
for project_id in ("alpha-steps", "beta-steps"):
    ok(client.post("/tenancy/projects", json={
        "id": project_id, "organization_id": "steps-org", "display_name": project_id,
    }), f"project {project_id}", 201)

props = {"name": {"type": "string"}}
with SessionLocal() as db:
    db.add_all([
        models.DataAsset(id="alpha-in", project_id="alpha-steps", display_name="Alpha in", description=None, kind="dataset", asset_schema={}, records=[{"id": "a1", "name": "A"}], created_at=1, updated_at=1),
        models.DataAsset(id="alpha-side", project_id="alpha-steps", display_name="Alpha side", description=None, kind="dataset", asset_schema={}, records=[{"id": "a1", "extra": "x"}], created_at=1, updated_at=1),
        models.DataAsset(id="beta-secret", project_id="beta-steps", display_name="Beta secret", description=None, kind="dataset", asset_schema={}, records=[{"id": "a1", "salary": 999}], created_at=1, updated_at=1),
        models.ObjectType(id="alpha-ot", project_id="alpha-steps", display_name="Alpha OT", description=None, properties=props, created_at=1, updated_at=1),
        models.ObjectType(id="beta-ot", project_id="beta-steps", display_name="Beta OT", description=None, properties=props, created_at=1, updated_at=1),
        models.ObjectType(id="beta-managed-ot", project_id="default", display_name="Managed", description=None, properties={**props, "__manager": {"project_id": "beta-steps"}}, created_at=1, updated_at=1),
    ])
    db.flush()
    db.add_all([
        models.LinkType(id="alpha-lt", project_id="alpha-steps", display_name="Alpha LT", description=None, source_object_type_id="alpha-ot", target_object_type_id="alpha-ot", cardinality="MANY_TO_MANY"),
        models.LinkType(id="beta-lt", project_id="beta-steps", display_name="Beta LT", description=None, source_object_type_id="beta-ot", target_object_type_id="beta-ot", cardinality="MANY_TO_MANY"),
    ])
    db.commit()

    # The helper itself: own references and missing ones pass, foreign ones are named.
    own = [
        {"operation": "join", "right_asset_id": "alpha-side", "on": "id"},
        {"operation": "union", "asset_id": "alpha-side"},
        {"type": "map_to_ontology", "object_type_id": "alpha-ot"},
        {"operation": "link_objects", "link_type_id": "alpha-lt"},
        {"operation": "join", "right_asset_id": "no-such-asset"},
        {"operation": "filter", "field": "name"},
        "not-a-step",
    ]
    check(pipeline_step_reference_errors(db, "alpha-steps", own) == [], "own and missing references pass")
    foreign = [
        {"operation": "join", "right_asset_id": "beta-secret"},
        {"operation": "union", "asset_id": "beta-secret"},
        {"operation": "map_to_ontology", "object_type_id": "beta-ot"},
        {"type": "map_to_ontology", "object_type_id": "beta-managed-ot"},
        {"operation": "link_objects", "link_type_id": "beta-lt"},
    ]
    errors = pipeline_step_reference_errors(db, "alpha-steps", foreign)
    check(len(errors) == 5, f"each foreign reference named: {errors}")
    check(errors[0].startswith("Step 0 (join)") and "dataset" in errors[0], errors[0])
    check("object type" in errors[3], "a type owned through __manager counts as the manager's project")
    check(pipeline_step_reference_errors(db, "beta-steps", foreign) == [], "the same steps pass in their own project")

permissions = ["view", "edit", "execute", "deploy", "administer"]
alpha = production_auth.Principal("alpha-steps-user", "Alpha", None, ["administrator"], permissions, organization_id="steps-org", project_ids=["alpha-steps"])
app.dependency_overrides[production_auth.current_principal] = lambda: alpha

base = {"project_id": "alpha-steps", "input_asset_id": "alpha-in"}
for step, label in (
    ({"operation": "join", "right_asset_id": "beta-secret", "on": "id"}, "join"),
    ({"operation": "union", "asset_id": "beta-secret"}, "union"),
    ({"operation": "map_to_ontology", "object_type_id": "beta-ot", "id_field": "id"}, "map_to_ontology"),
    ({"operation": "link_objects", "link_type_id": "beta-lt"}, "link_objects"),
):
    body = ok(client.post("/pipelines", json={**base, "id": f"bad-{label}", "display_name": label, "steps": [step]}), f"refuse foreign {label}", 409)
    check("another project" in str(body.get("detail")), f"{label} detail says why")

ok(client.post("/pipelines", json={**base, "id": "good", "display_name": "good", "steps": [
    {"operation": "join", "right_asset_id": "alpha-side", "on": "id"},
]}), "own join accepted")
run = ok(client.post("/pipelines/good/run"), "run own pipeline")
check(run["status"] == "SUCCESS", f"own pipeline runs: {run['status']}")

# A pipeline saved before the check still names a foreign dataset: its run fails, and
# nothing of beta's reaches alpha's output.
with SessionLocal() as db:
    db.add(models.PipelineDefinition(id="legacy", project_id="alpha-steps", display_name="legacy", description=None, input_asset_id="alpha-in", output_asset_id=None, mode="batch", schedule=None, steps=[{"operation": "join", "right_asset_id": "beta-secret", "on": "id"}], created_at=1, updated_at=1))
    db.commit()
run = ok(client.post("/pipelines/legacy/run"), "run legacy pipeline")
check(run["status"] == "FAILED", f"legacy foreign join fails: {run['status']}")
check("salary" not in str(run), "no foreign field in the failed run")

with SessionLocal() as db:
    legacy = db.get(models.PipelineDefinition, "legacy")
    try:
        execute_pipeline_steps(db, pipeline=legacy, run_id="direct", input_asset=db.get(models.DataAsset, "alpha-in"))
    except ValueError as exc:
        check("another project" in str(exc), "direct call raises")
    else:
        check(False, "direct call should raise")

print(f"test_pipeline_step_project_scope: {passed} checks passed")
