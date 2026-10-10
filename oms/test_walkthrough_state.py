"""The walkthrough's steps come from the server, true and runnable (GOAL_HOME H12a).

Command Center's workflow said a step was done or open by rules that were not true: triage
"complete" whenever any pending approval of any type was in scope, approval "available" with nothing
staged, the action "available" after a rejection, imports and runs of other projects counted, and
the next step pointing at the optional import after the sample data. Nothing in a step said what it
did or whether this caller could take it. Now one builder, `_workflow_steps`, makes the steps for
Command Center's workflow, the workflow-state route and the new `GET /ui-state/walkthrough`; the
statuses follow the escalation itself; each step says the route it runs (`run`), the page it opens
(`href`) and why it cannot be taken now (`reason`, by the route's own two gates).

Each claim below was run once failing with the part it defends taken away.
"""
import json
import os
import re
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'walkthrough_state.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import asset_reliability_scenario as scenario  # noqa: E402
from app import models, models_action, production_auth, tenancy, workspace_routes  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import WORKSPACE_VIEWS, app  # noqa: E402
from request_cost import counting, summarize  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def answer(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content and "json" in response.headers.get("content-type", "") else response.text


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


def run(path, method="get", expected=200, **kwargs):
    """The answer, and every statement the request ran, witnessed from before it starts to after it ends."""
    with counting(engine) as statements:
        response = getattr(client, method)(path, **kwargs)
    return answer(response, path, expected), list(statements)


def on(table, statements):
    return [statement for statement in statements if re.search(rf"\bFROM {table}\b", statement)]


def fresh():
    """An empty database, for a claim that must start from nothing."""
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


P = production_auth.Principal
admin = P("h12-admin", "Admin", None, ["administrator"], ["*"], project_ids=["*"])
viewer = P("h12-viewer", "Viewer", None, ["viewer"], ["view"], project_ids=["default"])
editor = P("h12-editor", "Editor", None, ["editor"], ["view", "edit"], project_ids=["default"])
operator = P("h12-operator", "Operator", None, ["operator"], ["view", "execute"], project_ids=["default"])
exporter = P("h12-exporter", "Exporter", None, ["viewer"], ["view", "export"], project_ids=["default"])
# Edit, execute and export in default by membership, and view alone of its own: the global gate apart.
member = P("h12-member", "Member", None, ["viewer"], ["view"], project_ids=[])
# Every permission of its own, but default only viewed: the project gate apart.
split = P("h12-split", "Split", None, ["operator"], ["view", "edit", "execute", "export"], project_ids=["beta"])
beta = P("h12-beta", "Beta", None, ["viewer"], ["view"], project_ids=["beta"])


def memberships():
    with SessionLocal() as db:
        db.add(tenancy.ProjectMembership(id="membership_h12_member", project_id="default", principal_id="h12-member",
                                         role="operator", permissions=[], created_at=1, updated_at=1))
        db.add(tenancy.ProjectMembership(id="membership_h12_split", project_id="default", principal_id="h12-split",
                                         role="viewer", permissions=[], created_at=1, updated_at=1))
        db.commit()


def walkthrough():
    return answer(client.get("/ui-state/walkthrough"), "the walkthrough")


def step(page, step_id):
    return next(item for item in page["steps"] if item["id"] == step_id)


def statuses(page):
    return {item["id"]: item["status"] for item in page["steps"]}


def take(page, step_id, body=None, expected=200):
    """A step's run, as the walkthrough offers it: its own method and path."""
    offered = step(page, step_id)["run"]
    kwargs = {"json": body if body is not None else {}} if offered["method"] == "POST" else {}
    return answer(client.request(offered["method"], offered["path"], **kwargs), f"{step_id}'s run", expected)


# One builder: count its calls from each of the three routes.
calls = {"n": 0}
real_steps = scenario._workflow_steps


def counted(*args, **kwargs):
    calls["n"] += 1
    return real_steps(*args, **kwargs)


scenario._workflow_steps = counted


def agree(state):
    """W1: the three routes give one list of steps, from one call of the builder each."""
    for who, principal in (("admin", admin), ("viewer", viewer), ("operator", operator)):
        use(principal)
        bodies = []
        for path in ("/ui-state/walkthrough", "/ui-state/command-center", "/scenarios/asset-reliability/workflow-state"):
            calls["n"] = 0
            body = answer(client.get(path), f"{who} {path} {state}")
            check(calls["n"] == 1, f"{state}: {path} did not call _workflow_steps once ({calls['n']}): the walkthrough did not call _workflow_steps")
            bodies.append(body if path.endswith("walkthrough") else (body["workflow"] if "workflow" in body else body))
        walk, command, workflow = bodies
        check(walk["steps"] == command["steps"] == workflow["steps"],
              f"{state}: for {who} the walkthrough says {statuses(walk)}, Command Center {statuses(command)}, workflow-state {statuses(workflow)}")
        check(walk["current_step"] == command["current_step"] == workflow["current_step"],
              f"{state}: for {who} the next step is {walk['current_step']} here, {command['current_step']} in Command Center")
    use(admin)


memberships()

# --- On an empty database ----------------------------------------------------------------------
# W9. Eight steps; only the sample data can be taken, and triage says what it waits for.
use(admin)
empty = walkthrough()
check(len(empty["steps"]) == 8 and empty["title"] == scenario.WALKTHROUGH_TITLE, f"an empty database gave {len(empty['steps'])} steps")
offered = [item["id"] for item in empty["steps"] if item["run"] and not item["reason"]]
check(offered == ["bootstrap"], f"on an empty database the admin may take {offered}, not the sample data alone")
check(step(empty, "triage")["reason"] == "Waits for Start with sample data.",
      f"triage on an empty database says {step(empty, 'triage')['reason']!r}")
# W7. The next step on an empty database.
check(empty["current_step"] == "bootstrap", f"an empty database's next step is {empty['current_step']}")
# W8. A viewer of beta alone reads nothing of default's walkthrough.
use(beta)
refused = client.get("/ui-state/walkthrough")
check(refused.status_code == 403 and "Project permission 'view' is required" in refused.text,
      f"a viewer of beta read default's walkthrough: {refused.status_code} {refused.text[:200]}")
agree("empty")

# --- The walk ----------------------------------------------------------------------------------
use(admin)
take(walkthrough(), "bootstrap")
after_sample = walkthrough()
check(step(after_sample, "bootstrap")["status"] == "complete", "the sample data's run left its step open")
agree("after the sample data")

# W6.c and W7: nothing staged yet, so approval waits; the next step is triage, not the optional import.
check(step(after_sample, "approval")["status"] == "blocked" and step(after_sample, "approval")["reason"] == "Waits for Run reliability triage.",
      f"Approve governed action is {step(after_sample, 'approval')['status']} with nothing to approve")
check(after_sample["current_step"] == "triage", f"after the sample data the walkthrough points at {after_sample['current_step']}")
# W1b. Asked about another asset, Command Center's and workflow-state's steps are still the walkthrough's:
# the asset triage runs on, so a step's gate and its run name the same asset.
for path in ("/scenarios/asset-reliability/workflow-state?asset_id=nope", "/ui-state/command-center?asset_id=nope"):
    other = answer(client.get(path), path)
    other = other.get("workflow", other)
    check(other["steps"] == after_sample["steps"], f"{path} builds its steps for the asset it was asked about, not the one triage runs on: {statuses(other)}")

# W5. Who may run: the reason is the gate that refuses, and the server refuses what is refused.
expected_reasons = {
    "admin": (admin, None, None, "Waits for Execute governed action."),
    "viewer": (viewer, "Needs the edit permission.", "Needs the execute permission.", "Needs the export permission."),
    "member": (member, "Needs the edit permission.", "Needs the execute permission.", "Needs the export permission."),
    "split": (split, "Needs edit permission in project default.", "Needs execute permission in project default.", "Needs export permission in project default."),
    "editor": (editor, None, "Needs the execute permission.", "Needs the export permission."),
    "operator": (operator, "Needs the edit permission.", None, "Needs the export permission."),
    "exporter": (exporter, "Needs the edit permission.", "Needs the execute permission.", "Waits for Execute governed action."),
}
messages = {
    ("viewer", "bootstrap"): "the viewer is offered Start with sample data, which the server refuses with 403",
    ("editor", "triage"): "the editor is offered Run reliability triage, which the server refuses",
    ("member", "triage"): "member, who executes in default only by membership, is offered Run reliability triage, which the global gate refuses",
    ("split", "triage"): "split, who only views default, is offered Run reliability triage, which the project gate refuses",
    ("operator", "report"): "the operator is offered Export proof report, which needs export",
}
for who, (principal, *reasons) in expected_reasons.items():
    use(principal)
    page = walkthrough()
    for step_id, reason in zip(("bootstrap", "triage", "report"), reasons):
        said = step(page, step_id)["reason"]
        check(said == reason, messages.get((who, step_id), f"{who}'s {step_id} says {said!r}, not {reason!r}"))
        if reason and reason.startswith("Needs"):
            probe = take(page, step_id, {"asset_id": "nope"} if step_id == "triage" else None, expected=403)
            gate = "Project permission" if "in project" in reason else "Permission"
            check(gate in json.dumps(probe), f"{who}'s {step_id} was refused by the other gate: {probe}")
        elif step_id == "triage" and reason is None:
            take(page, step_id, {"asset_id": "nope"}, expected=404)
        elif step_id == "bootstrap" and reason is None and who != "admin":
            take(page, step_id)

# W3. Each link is a page of this app; approval opens Ops' Approvals; the report links nowhere.
use(admin)
for item in after_sample["steps"]:
    href = item["href"]
    if href is not None:
        view = re.match(r"^/workspace/([^/?#]+)", href)
        check(view and view.group(1) in WORKSPACE_VIEWS, f"{item['id']} links to {href}, not a page of this app")
check(step(after_sample, "approval")["href"] == workspace_routes.workspace_href("ops", tab="approvals"),
      "the approval step opens Command Center, not Ops' Approvals where the decision is gated")
check(step(after_sample, "report")["href"] is None, "the report step links to an API path that writes an audit row when followed")
# W4. Only the three that run have a run, and Command Center's primary actions are those runs.
check([item["id"] for item in after_sample["steps"] if item["run"]] == ["bootstrap", "triage", "report"],
      f"steps with a run: {[item['id'] for item in after_sample['steps'] if item['run']]}")
state = answer(client.get("/ui-state/command-center"), "Command Center")
check([(action["id"], action["method"], action["path"]) for action in state["primary_actions"]]
      == [(item["id"], item["run"]["method"], item["run"]["path"]) for item in after_sample["steps"] if item["run"]],
      f"Command Center's primary actions name other routes than the walkthrough's runs: {state['primary_actions']}")

# Triage, as the walkthrough runs it.
use(admin)
take(walkthrough(), "triage")
staged = walkthrough()
check(statuses(staged)["triage"] == "complete" and statuses(staged)["approval"] == "active",
      f"after triage: {statuses(staged)}")
check(step(staged, "triage")["evidence_id"] == step(staged, "approval")["evidence_id"], "triage names another approval than the approval step")
agree("after triage")

# Approve, then execute, as Ops and Command Center do.
first_id = step(staged, "approval")["evidence_id"]
answer(client.post(f"/approvals/{first_id}/decision", json={"actor": "h12", "decision": "APPROVED", "reason": "H12"}), "the approval")
approved = walkthrough()
# W6.a. Triage stays done once its escalation is decided.
check(step(approved, "triage")["status"] == "complete", "after the approval was decided triage says available")
check(statuses(approved)["approval"] == "complete" and statuses(approved)["action"] == "active", f"after the approval: {statuses(approved)}")
agree("after the approval")
with SessionLocal() as db:
    approval_row = db.get(models_action.ApprovalRequest, first_id)
    action_type_id, parameters = approval_row.action_type_id, dict(approval_row.parameters)
answer(client.post("/actions/execute", json={"action_type_id": action_type_id, "parameters": parameters,
                                             "idempotency_key": f"h12-{first_id}", "actor": "h12", "approval_request_id": first_id}), "the execution")
executed = walkthrough()
check(statuses(executed)["action"] == "complete" and statuses(executed)["report"] == "available", f"after the execution: {statuses(executed)}")
agree("after the execution")

# The report, as the walkthrough runs it: a download.
report = take(executed, "report")
check(isinstance(report, str) and report.startswith("#"), f"the report's run did not answer markdown: {str(report)[:120]}")
done = walkthrough()
check(statuses(done)["report"] == "complete", f"after the export: {statuses(done)}")
# W7. After the last step nothing is next.
check(done["current_step"] is None, f"after every step the walkthrough still points at {done['current_step']}")
agree("after the export")

# W2. Lean: a dozen statements, none of the summary's, whatever else the project holds.
page, statements = run("/ui-state/walkthrough")
check(len(statements) <= 12 and not on("ops_alert_events", statements) and not on("ops_incidents", statements),
      f"the walkthrough ran {len(statements)} statements and read ops_alert_events: it builds Command Center's whole summary")
check(summarize(statements)["worst_repeat"] <= 2, f"the walkthrough repeats a statement shape {summarize(statements)['worst_repeat']} times")
check(len(json.dumps(page).encode()) <= 4096, f"the walkthrough's body is {len(json.dumps(page).encode())} bytes")
with SessionLocal() as db:
    for i in range(30):
        db.add(models.ObjectInstance(id=f"h12_asset_{i}", project_id="default", object_type_id="asset",
                                     properties={"name": f"Asset {i}"}, lineage={}, created_at=1, updated_at=1))
    db.commit()
_, more = run("/ui-state/walkthrough")
check(len(more) == len(statements), f"30 more assets cost {len(more)} statements, not {len(statements)}")
# Command Center scores every asset: the rules and scorecards are read once for the project, not per asset.
_, scored = run("/ui-state/command-center")
check(len(on("decision_rules", scored)) <= 1 and len(on("decision_scorecards", scored)) <= 1,
      f"Command Center read the rules {len(on('decision_rules', scored))} times and the scorecards {len(on('decision_scorecards', scored))} for 32 assets: once per asset")

# A second triage, a second later, rejected.
time.sleep(1.1)
take(walkthrough(), "triage")
second = walkthrough()
second_id = step(second, "approval")["evidence_id"]
with SessionLocal() as db:
    first_row, second_row = db.get(models_action.ApprovalRequest, first_id), db.get(models_action.ApprovalRequest, second_id)
    check(second_id != first_id and second_row.created_at > first_row.created_at,
          "the second triage staged no later approval, so the rejection below proves nothing")
answer(client.post(f"/approvals/{second_id}/decision", json={"actor": "h12", "decision": "REJECTED", "reason": "H12"}), "the rejection")
rejected = walkthrough()
# W6.d and W7. After a rejection there is nothing to approve or execute, and triage is next.
check(statuses(rejected)["action"] == "blocked", "Execute governed action is offered after a rejection; the server answers 403")
check(statuses(rejected)["approval"] == "blocked" and statuses(rejected)["triage"] == "available",
      f"after the rejection: {statuses(rejected)}")
check(rejected["current_step"] == "triage", f"after the rejection the walkthrough points at {rejected['current_step']}")
check(step(rejected, "triage")["evidence_id"] is None, f"after the rejection triage still names {step(rejected, 'triage')['evidence_id']}, an escalation no longer staged")
agree("after the rejection")

# --- Claims that insert rows, each from an empty database ---------------------------------------
# W6.b. Another project's approval of another action is not this scenario's triage.
fresh()
with SessionLocal() as db:
    db.add(models.ActionType(id="beta_other", project_id="beta", display_name="Beta other", description=None, parameters={}, rules={}))
    db.flush()
    db.add(models_action.ApprovalRequest(id="beta-approval", project_id="beta", action_type_id="beta_other", requester="x",
                                         parameters={}, status="PENDING", created_at=int(time.time())))
    db.commit()
use(admin)
lonely = walkthrough()
check(step(lonely, "triage")["status"] != "complete" and step(lonely, "triage")["evidence_id"] != "beta-approval",
      "another project's approval of another action completes triage")

# W6.e. Another project's import and run are not the viewer's.
fresh()
memberships()
from app import imports_ops  # noqa: E402

with SessionLocal() as db:
    now = int(time.time())
    db.add(imports_ops.ImportJob(id="beta-import", project_id="beta", source_type="csv", filename="b.csv", display_name="Beta import",
                                 created_at=now, updated_at=now))
    db.add(models.DataAsset(id="beta-asset", project_id="beta", display_name="Beta asset", description=None, created_at=now, updated_at=now))
    db.flush()
    db.add(models.PipelineDefinition(id="beta-pipeline", project_id="beta", display_name="Beta pipeline", description=None,
                                     input_asset_id="beta-asset", steps=[], created_at=now, updated_at=now))
    db.flush()
    db.add(models.PipelineRun(id="beta-run", project_id="beta", pipeline_id="beta-pipeline", input_asset_id="beta-asset", status="SUCCESS", created_at=now))
    db.commit()
use(viewer)
mine = walkthrough()
check(step(mine, "import")["status"] == "available", "a viewer of default sees beta's import complete Import or connect data")
check(step(mine, "pipeline")["status"] == "available", "a viewer of default sees beta's run complete Deliver pipeline")
for path in ("/ui-state/walkthrough", "/ui-state/command-center", "/scenarios/asset-reliability/workflow-state"):
    text = client.get(path).text
    check("beta-import" not in text and "beta-run" not in text, f"{path} names beta's import or run to a viewer of default")

# W6.g. Triage scores the asset and escalates the work order: with the work order missing it waits,
# and with the asset in a project the caller may only view, it is refused there.
fresh()
with SessionLocal() as db:
    for type_id in ("asset", "work_order"):
        db.add(models.ObjectType(id=type_id, project_id="default", display_name=type_id, description=None, properties={},
                                 created_at=1, updated_at=1))
    db.flush()
    db.add(models.ObjectInstance(id=scenario.HIGH_RISK_ASSET_ID, project_id="default", object_type_id="asset",
                                 properties={}, lineage={}, created_at=1, updated_at=1))
    db.commit()
use(admin)
alone = step(walkthrough(), "triage")
check(alone["status"] == "blocked" and alone["reason"] == "Waits for Start with sample data.",
      f"with the work order missing triage is {alone['status']}, {alone['reason']!r}: it offers a run the route answers 404")
gamma = P("h12-gamma", "Gamma", None, ["operator"], ["view", "execute"], project_ids=["default"])
with SessionLocal() as db:
    db.get(models.ObjectInstance, scenario.HIGH_RISK_ASSET_ID).project_id = "gamma"
    db.add(models.ObjectInstance(id=scenario.DEFAULT_WORK_ORDER_ID, project_id="default", object_type_id="work_order",
                                 properties={}, lineage={}, created_at=1, updated_at=1))
    db.add(tenancy.ProjectMembership(id="membership_h12_gamma", project_id="gamma", principal_id="h12-gamma",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()
use(gamma)
elsewhere = step(walkthrough(), "triage")
check(elsewhere["reason"] == "Needs execute permission in project gamma.",
      f"triage on an asset in gamma, which this caller only views, says {elsewhere['reason']!r}: the route refuses it there")

# W6.h. The action this approval ran is the one it records, not the newest escalation action: an older
# approval run after it leaves this one's action done, where execute would answer 409.
fresh()
with SessionLocal() as db:
    db.add(models.ActionType(id="escalate_work_order", project_id="default", display_name="Escalate", description=None,
                             parameters={}, rules={"requires_approval": True}))
    db.flush()
    for approval_id, created, ran in (("e_old", 1_800_000_000, 1_800_000_200), ("a_new", 1_800_000_100, 1_800_000_150)):
        db.add(models_action.ApprovalRequest(id=approval_id, project_id="default", action_type_id="escalate_work_order", requester="x",
                                             parameters={"n": approval_id}, status="APPROVED", created_at=created, decided_at=created,
                                             consumed_at=ran, consumed_by_outbox_event_id=f"out_{approval_id}"))
        db.add(models_action.OutboxEvent(id=f"out_{approval_id}", project_id="default", action_type_id="escalate_work_order",
                                         payload={"approval_request_id": approval_id}, status="SUCCESS", created_at=ran))
    db.commit()
use(admin)
ran = walkthrough()
check(step(ran, "approval")["evidence_id"] == "a_new" and step(ran, "action")["status"] == "complete"
      and step(ran, "action")["evidence_id"] == "out_a_new",
      f"an older approval run after the newest put its action back to {step(ran, 'action')['status']}: execute would answer 409")

# W6.f. Equal times broken by the id, whichever order the rows went in: the approval step names the
# inbox's first row.
for order in (("f_a", "f_b"), ("f_b", "f_a")):
    fresh()
    with SessionLocal() as db:
        db.add(models.ActionType(id="escalate_work_order", project_id="default", display_name="Escalate", description=None,
                                 parameters={}, rules={"requires_approval": True}))
        db.flush()
        for approval_id in order:
            db.add(models_action.ApprovalRequest(id=approval_id, project_id="default", action_type_id="escalate_work_order",
                                                 requester="x", parameters={"n": approval_id}, status="PENDING", created_at=1_800_000_000))
        db.commit()
    use(admin)
    named = step(walkthrough(), "approval")["evidence_id"]
    inbox = answer(client.get("/approvals?status=PENDING&limit=1"), "the newest open approval")["approvals"][0]["id"]
    check(named == inbox == "f_b", f"equal times not broken by id: the approval step names {named}, the inbox {inbox} (inserted {order})")

scenario._workflow_steps = real_steps
app.dependency_overrides.clear()
print(f"Walkthrough state verified: {passed} assertions passed (one builder, true statuses, runs as given, refused by the route's gates, lean).")
engine.dispose()
tmpdir.cleanup()
