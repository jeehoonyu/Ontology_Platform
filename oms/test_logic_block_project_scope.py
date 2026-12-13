"""Logic function blocks act only inside the function's project.

`apply_action` applied whatever action a block named, so a function in one project
changed another project's objects through that project's action; `propose_action` put
another project's action into the proposals; `evaluate_alert_rules` evaluated every
project's events; and `run_runbook` ran another project's runbook. Each now stays in the
function's project, and a resource outside it reads as missing.

Run from the repository root:  python oms/test_logic_block_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'logic_blocks.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from app import models, ops_control  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.runtime import execute_logic_blocks  # noqa: E402

Base.metadata.create_all(bind=engine)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def fn(project, blocks):
    return models.LogicFunction(id=f"fn-{len(blocks)}-{project}", project_id=project, display_name="f", description="",
                                blocks=blocks, input_schema={}, output_schema={}, approval_required=False,
                                created_at=1, updated_at=1)


def refused(db, function, label):
    try:
        execute_logic_blocks(db, logic_function=function, inputs={})
    except Exception as exc:  # ValueError from the runtime, HTTPException from ops_control
        text = str(getattr(exc, "detail", exc))
        check("not found" in text, f"{label}: {text}")
    else:
        check(False, f"{label} should be refused")


props = {"state": {"type": "string"}}
with SessionLocal() as db:
    ops_control._ensure_tables(db)
    db.add_all([
        models.ObjectType(id="alpha-case", project_id="alpha", display_name="A", description=None, properties=props, created_at=1, updated_at=1),
        models.ObjectType(id="beta-case", project_id="beta", display_name="B", description=None, properties=props, created_at=1, updated_at=1),
    ])
    db.flush()
    db.add_all([
        models.ObjectInstance(id="alpha-1", project_id="alpha", object_type_id="alpha-case", properties={"state": "open"}, lineage={}, created_at=1, updated_at=1),
        models.ObjectInstance(id="beta-1", project_id="beta", object_type_id="beta-case", properties={"state": "open"}, lineage={}, created_at=1, updated_at=1),
        models.ActionType(id="alpha-close", project_id="alpha", display_name="Close A", description=None, parameters={}, rules={
            "object_mutations": [{"object_type_id": "alpha-case", "object_id": "alpha-1", "set": {"state": "closed"}}]}),
        models.ActionType(id="beta-close", project_id="beta", display_name="Close B", description=None, parameters={}, rules={
            "object_mutations": [{"object_type_id": "beta-case", "object_id": "beta-1", "set": {"state": "closed"}}]}),
        ops_control.Runbook(id="alpha-rb", project_id="alpha", display_name="A", description=None, steps=[], enabled=True, created_at=1, updated_at=1),
        ops_control.Runbook(id="beta-rb", project_id="beta", display_name="B", description=None, steps=[], enabled=True, created_at=1, updated_at=1),
        ops_control.OpsEvent(id="alpha-ev", project_id="alpha", source="s", event_type="e", severity="critical", status="OPEN", title="a", payload={}, created_at=1),
        ops_control.OpsEvent(id="beta-ev", project_id="beta", source="s", event_type="e", severity="critical", status="OPEN", title="b", payload={}, created_at=2),
    ])
    db.commit()

    # apply_action: own action applies; another project's reads as missing and changes nothing.
    run = execute_logic_blocks(db, logic_function=fn("alpha", [{"type": "apply_action", "action_type_id": "alpha-close"}]), inputs={})
    check(run["outputs"]["applied_action"]["mutated_object_ids"] == ["alpha-1"], "own action applied")
    refused(db, fn("alpha", [{"type": "apply_action", "action_type_id": "beta-close"}, {"type": "set_output", "key": "x", "value": 1}]), "foreign apply_action")
    db.flush()
    check(db.get(models.ObjectInstance, "beta-1").properties["state"] == "open", "beta's object unchanged")

    # propose_action: same rule.
    run = execute_logic_blocks(db, logic_function=fn("alpha", [{"type": "propose_action", "action_type_id": "alpha-close"}]), inputs={})
    check([p["action_type_id"] for p in run["proposed_actions"]] == ["alpha-close"], "own action proposed")
    refused(db, fn("alpha", [{"type": "propose_action", "action_type_id": "beta-close"}, {"type": "set_output", "key": "y", "value": 1}]), "foreign propose_action")

    # run_runbook: own runs, another project's reads as missing.
    run = execute_logic_blocks(db, logic_function=fn("alpha", [{"type": "run_runbook", "runbook_id": "alpha-rb"}]), inputs={})
    check(run["outputs"].get("runbook"), "own runbook ran")
    refused(db, fn("alpha", [{"type": "run_runbook", "runbook_id": "beta-rb"}, {"type": "set_output", "key": "z", "value": 1}]), "foreign run_runbook")

    # evaluate_alert_rules: counts only the function's project's events.
    run = execute_logic_blocks(db, logic_function=fn("alpha", [{"type": "evaluate_alert_rules"}]), inputs={})
    check(run["outputs"]["alerts"]["evaluated_events"] == 1, f"only alpha's event evaluated: {run['outputs']['alerts']}")

print(f"test_logic_block_project_scope: {passed} checks passed")
