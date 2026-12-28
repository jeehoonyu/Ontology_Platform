"""Agent versions, release on a passing eval, and feedback on runs (G1 of PLAN_EVALS_ROUND_2026-12-28).

A scripted model (oms/scripted_model.py; no network) answers the agent, so a model-mode eval
suite passes or fails on what it is written to check. Against it:

- saving the tool configuration or the agent's own fields records a version when what decides
  behaviour changed, and nothing when it did not; a description is not behaviour; an on-demand
  record of an unchanged agent returns the latest version;
- two versions diff field by field (ids added and removed, tools by name);
- an agent with no version gets version 1 the first time it is read or invoked; a configuration
  changed some other way gets the next version when the agent next runs;
- invoke responses, stored runs and a model-mode eval run's summary name the version used;
- a release is refused (409, with the reason) with no run, with runs only on another version, with
  a failing run, for a keyword suite and for a suite that targets another agent, and allowed with
  a passing model-mode run on exactly that version; releases are kept and the last one is the
  release;
- feedback is one per person per run, and posting again replaces it; a person takes back only
  their own (404 with none), and the counts follow;
- another project's caller reads versions, feedback and runs as not found; a viewer reads but
  cannot record, release or edit; an editor without publish cannot release.

Run:
  python oms/test_agent_versions.py
"""
import json
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'agent_versions.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import agent_versions, aip_agents, models  # noqa: E402
from scripted_model import call, say, scripted_provider  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    success = response.status_code == expect or (expect == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:1500]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {json.dumps(payload, default=str)[:2500] if payload is not None else ''}"
    passed += 1


# --- fixture, as the local administrator ---------------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "ver-org", "display_name": "Versions"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ver-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}}}), "customer type")
ok(client.post("/object-types", json={"id": "order", "display_name": "Order", "project_id": "alpha", "properties": {
    "total": {"type": "number"}}}), "order type")
ok(client.post("/object-types", json={"id": "beta_thing", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")
for i in range(4):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver"}}), f"customer {i}")

GOLD = {"object_type_id": "customer", "filters": {"tier": "gold"}}
scripted_provider(client, "alpha", [
    call("search_objects", GOLD, round=0),
    say("Gold customers: [cust-0] [cust-2].", last_tool_name="search_objects"),
], provider_id="script")
for agent_id in ("helper", "other", "fresh", "fresh_invoke"):
    ok(client.post("/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": "alpha",
                                    "allowed_object_types": ["customer"], "allowed_actions": []}), f"agent {agent_id}")
ok(client.post("/agents", json={"id": "beta_agent", "display_name": "Beta", "project_id": "beta",
                                "allowed_object_types": ["beta_thing"], "allowed_actions": []}), "beta agent")


def suite(suite_id, cases, *, target="helper", project="alpha", expect=200, **criteria):
    return ok(client.post("/eval-suites", json={"id": suite_id, "project_id": project, "display_name": suite_id,
                                                 "target_agent_id": target, "cases": cases, "criteria": criteria}),
              f"suite {suite_id}", expect)


GOLD_CASE = {"id": "gold", "prompt": "Which customers are gold?", "expect_tools": ["search_objects"],
             "expect_answer_contains": "Gold customers"}
suite("passing", [GOLD_CASE], mode="model")
suite("failing", [{**GOLD_CASE, "expect_answer_contains": "Platinum"}], mode="model")
suite("keyword", [{"prompt": "Which customers are gold?"}])
suite("other-agent", [GOLD_CASE], target="other", mode="model")
suite("beta-suite", [{"prompt": "x"}], target="beta_agent", project="beta", mode="model")

# --- callers -------------------------------------------------------------------------------------
for account in ("ver-editor", "ver-second", "ver-viewer", "ver-beta", "ver-writer"):
    ok(client.post("/admin/service-accounts", json={"id": account, "display_name": account, "organization_id": "ver-org"}),
       f"service account {account}", 201)


def token(account, *scopes):
    return {"Authorization": "Bearer " + ok(client.post("/admin/tokens", json={
        "principal_type": "service_account", "principal_id": account, "scopes": list(scopes)}), "token", 201)["token"]}


ALPHA = ("view", "edit", "execute", "publish")
H = token("ver-editor", *[f"project:alpha:{p}" for p in ALPHA])
SECOND = token("ver-second", "project:alpha:view")
VIEWER = token("ver-viewer", "project:alpha:view")
WRITER = token("ver-writer", "project:alpha:view", "project:alpha:edit", "project:alpha:execute")
BETA = token("ver-beta", *[f"project:beta:{p}" for p in ALPHA])
os.environ["AUTH_MODE"] = "oidc"

try:
    # --- 1. versions are recorded on a change and not on a no-op ----------------------------------
    TOOLS = {"tools": [{"name": "gold", "type": "object_query", "object_type_id": "customer", "filters": {"tier": "gold"}}],
             "retrieval": {"ontology": ["customer"]}, "model_provider_id": "script"}
    saved = ok(client.put("/aip/agents/helper/tools", json=TOOLS, headers=H), "first save of the tools")
    check(saved["agent_version"] == 1, "the first save of an agent without versions is version 1", saved)
    again = ok(client.put("/aip/agents/helper/tools", json=TOOLS, headers=H), "the same tools again")
    check(again["agent_version"] == 1, "saving the same configuration records nothing", again)
    listing = ok(client.get("/aip/agents/helper/versions", headers=H), "versions")
    check(listing["current_version"] == 1 and listing["released_version"] is None
          and [v["version"] for v in listing["versions"]] == [1], "one version, current, unreleased", listing)
    check(listing["versions"][0]["created_by"] == "ver-editor" and listing["versions"][0]["current"] is True
          and "snapshot" not in listing["versions"][0], "the list names who saved it, without the snapshot", listing)

    patched = ok(client.patch("/aip/agents/helper", json={"system_prompt": "Answer briefly.", "note": "brief"}, headers=H),
                 "change the prompt")
    check(patched["version_created"] is True and patched["version"]["version"] == 2
          and patched["system_prompt"] == "Answer briefly." and patched["version"]["note"] == "brief",
          "a new prompt is version 2, with its note", patched)
    same = ok(client.patch("/aip/agents/helper", json={"system_prompt": "Answer briefly."}, headers=H), "same prompt")
    check(same["version_created"] is False and same["version"]["version"] == 2, "the same prompt records nothing", same)
    described = ok(client.patch("/aip/agents/helper", json={"description": "Finds gold customers"}, headers=H),
                   "description only")
    check(described["version_created"] is False and described["description"] == "Finds gold customers",
          "a description is not behaviour: saved, no version", described)
    on_demand = ok(client.post("/aip/agents/helper/versions", json={"note": "checkpoint"}, headers=H),
                   "record on demand", 201)
    check(on_demand["created"] is False and on_demand["version"] == 2 and on_demand["note"] == "brief",
          "an on-demand record of an unchanged agent returns the latest version", on_demand)
    ok(client.patch("/aip/agents/helper", json={"allowed_object_types": ["beta_thing"]}, headers=H),
       "another project's object type", 403)
    ok(client.patch("/aip/agents/helper", json={"allowed_actions": ["no_such_action"]}, headers=H), "a missing action", 404)
    ok(client.patch("/aip/agents/helper", json={"display_name": None}, headers=H), "a null name", 422)
    check(ok(client.get("/aip/agents/helper/versions", headers=H), "after refusals")["current_version"] == 2,
          "refused changes record nothing")

    # --- 2. diff ----------------------------------------------------------------------------------
    diff = ok(client.get("/aip/agents/helper/versions/1/diff/2", headers=H), "diff 1 to 2")
    check(diff["same"] is False and [c["field"] for c in diff["changes"]] == ["system_prompt"]
          and diff["changes"][0]["old"] == "" and diff["changes"][0]["new"] == "Answer briefly.",
          "the diff names the prompt with its old and new value", diff)
    check(ok(client.get("/aip/agents/helper/versions/2/diff/2", headers=H), "diff 2 to 2")["same"] is True,
          "a version is the same as itself")
    ok(client.get("/aip/agents/helper/versions/2/diff/9", headers=H), "a missing version", 404)
    one = ok(client.get("/aip/agents/helper/versions/1", headers=H), "version 1")
    check([tool["name"] for tool in one["snapshot"]["tools"]] == ["gold"]
          and one["snapshot"]["model_provider_id"] == "script" and one["snapshot"]["allowed_object_types"] == ["customer"]
          and one["current"] is False and len(one["snapshot_hash"]) == 64,
          "one version carries its snapshot and hash", one)

    # --- 3. invoke names the version ----------------------------------------------------------------
    run = ok(client.post("/aip/agents/helper/invoke", json={"prompt": "Which customers are gold?"}, headers=H), "invoke")
    check(run["agent_version"] == 2 and run["llm"]["used"] is True, "a model invoke names version 2", run)
    runs = ok(client.get("/aip/agents/helper/runs", headers=H), "runs")
    check(runs[0]["run_id"] == run["run_id"] and runs[0]["agent_version"] == 2, "the stored run keeps it", runs)
    with SessionLocal() as db:
        check(db.get(aip_agents.AgentToolRun, run["run_id"]).agent_version == 2, "agent_tool_runs.agent_version")
    summary = ok(client.get("/aip/agents/helper/runs/summary", params={"limit": 5}, headers=H), "run summaries")
    check(summary["runs"][0]["run_id"] == run["run_id"] and summary["runs"][0]["agent_version"] == 2,
          "the run summary names the version", summary["runs"][0])
    trace = ok(client.get(f"/aip/agents/runs/{run['run_id']}/trace", headers=H), "the run's trace")
    check(trace["agent_version"] == 2, "the trace names the version", trace.get("agent_version"))

    # --- 4. release ---------------------------------------------------------------------------------
    refused = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "passing"}, headers=H),
                 "release with no run", 409)
    check(refused["detail"]["reason"] == "no_runs", "no run: refused, saying so", refused)
    first_run = ok(client.post("/eval-suites/passing/run", headers=H), "run the suite on version 2")
    check(first_run["status"] == "PASSED" and first_run["summary"]["agent_version"] == 2,
          "the eval run's summary names version 2", first_run["summary"])
    refused = ok(client.post("/aip/agents/helper/versions/1/release", json={"eval_suite_id": "passing"}, headers=H),
                 "release version 1", 409)
    check(refused["detail"]["reason"] == "no_run_on_version" and refused["detail"]["latest_run"]["agent_version"] == 2,
          "a passing run on another version does not release version 1", refused)
    failing = ok(client.post("/eval-suites/failing/run", headers=H), "the failing suite")
    check(failing["status"] == "FAILED" and failing["summary"]["agent_version"] == 2, "it fails on version 2", failing["summary"])
    refused = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "failing"}, headers=H),
                 "release on a failing suite", 409)
    check(refused["detail"]["reason"] == "no_passing_run_on_version" and refused["detail"]["runs_on_version"] == 1,
          "a failing run does not release", refused)
    keyword = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "keyword"}, headers=H),
                 "release on a keyword suite", 409)
    check(keyword["detail"]["reason"] == "suite_not_model_mode", "a keyword suite cannot release", keyword)
    other = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "other-agent"}, headers=H),
               "release on another agent's suite", 409)
    check(other["detail"]["reason"] == "suite_targets_another_agent", "another agent's suite cannot release", other)
    ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "beta-suite"}, headers=H),
       "another project's suite reads as missing", 404)
    ok(client.post("/aip/agents/helper/versions/7/release", json={"eval_suite_id": "passing"}, headers=H),
       "a missing version", 404)
    ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "passing"}, headers=WRITER),
       "an editor without publish cannot release", 403)
    released = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "passing"}, headers=H),
                  "release version 2")
    check(released["released"] is True and released["release_eval_run_id"] == first_run["id"]
          and released["released_by"] == "ver-editor" and released["release"]["eval_suite_id"] == "passing",
          "version 2 is released on the passing run", released)
    check(ok(client.get("/aip/agents/helper/versions", headers=H), "versions")["released_version"] == 2,
          "the list names the release")

    ok(client.patch("/aip/agents/helper", json={"system_prompt": "Answer in one line."}, headers=H), "version 3")
    refused = ok(client.post("/aip/agents/helper/versions/3/release", json={"eval_suite_id": "passing"}, headers=H),
                 "release version 3 before running it", 409)
    check(refused["detail"]["reason"] == "no_run_on_version", "version 3 needs its own run", refused)
    third_run = ok(client.post("/eval-suites/passing/run", headers=H), "run on version 3")
    check(third_run["summary"]["agent_version"] == 3, "the run names version 3", third_run["summary"])
    ok(client.post("/aip/agents/helper/versions/3/release", json={"eval_suite_id": "passing"}, headers=H), "release 3")
    check(ok(client.get("/aip/agents/helper/versions", headers=H), "versions")["released_version"] == 3, "3 is the release")
    rolled_back = ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "passing"}, headers=H),
                     "release 2 again")
    check(len(rolled_back["releases"]) == 2, "a version keeps each of its releases", rolled_back)
    listing = ok(client.get("/aip/agents/helper/versions", headers=H), "versions")
    check(listing["released_version"] == 2 and listing["current_version"] == 3
          and [v["released"] for v in listing["versions"]] == [True, True, False],
          "the last release is the release; the history stays", listing)

    # --- 5. lazy versions ---------------------------------------------------------------------------
    fresh = ok(client.get("/aip/agents/fresh/versions", headers=VIEWER), "a fresh agent read by a viewer")
    check(fresh["current_version"] == 1 and fresh["versions"][0]["created_by"] == "system"
          and fresh["versions"][0]["note"] == agent_versions.NOTE_FIRST, "reading it records version 1", fresh)
    fresh_run = ok(client.post("/aip/agents/fresh_invoke/invoke", json={"prompt": "hello"}, headers=H), "keyword invoke")
    check(fresh_run["agent_version"] == 1 and not (fresh_run.get("llm") or {}).get("used"),
          "a keyword invoke of an agent without versions runs as version 1", fresh_run)
    with SessionLocal() as db:
        agent = db.get(models.AgentDefinition, "helper")
        agent.system_prompt = "Changed behind the routes."
        db.commit()
    drifted = ok(client.post("/aip/agents/helper/invoke", json={"prompt": "Which customers are gold?"}, headers=H),
                 "invoke after a change outside the routes")
    check(drifted["agent_version"] == 4, "the run records the configuration it ran with as version 4", drifted)
    four = ok(client.get("/aip/agents/helper/versions/4", headers=H), "version 4")
    check(four["created_by"] == "system" and four["note"] == agent_versions.NOTE_DRIFT
          and four["snapshot"]["system_prompt"] == "Changed behind the routes.", "it says why it was recorded", four)

    # --- 6. feedback --------------------------------------------------------------------------------
    run_id = run["run_id"]
    posted = ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": 1, "comment": "Right answer"},
                            headers=VIEWER), "thumbs up")
    check(posted["replaced"] is False and posted["rating"] == 1 and posted["agent_version"] == 2
          and posted["created_by"] == "ver-viewer", "feedback is saved with the run's version", posted)
    replaced = ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": -1}, headers=VIEWER), "thumbs down")
    check(replaced["replaced"] is True and replaced["id"] == posted["id"] and replaced["rating"] == -1
          and replaced["comment"] is None, "posting again replaces the rating and the comment", replaced)
    ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": 1}, headers=SECOND), "a second person")
    mine = ok(client.get(f"/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "my feedback")
    check(mine["mine"]["rating"] == -1 and mine["up"] == 1 and mine["down"] == 1, "one each, mine is down", mine)
    nobody = ok(client.get(f"/aip/agents/runs/{fresh_run['run_id']}/feedback", headers=VIEWER), "a run with none")
    check(nobody["mine"] is None and nobody["up"] == 0 and nobody["down"] == 0, "none yet", nobody)
    ok(client.post(f"/aip/agents/runs/{drifted['run_id']}/feedback", json={"rating": 1}, headers=H), "on version 4")
    listed = ok(client.get("/aip/agents/helper/feedback", headers=VIEWER), "the agent's feedback")
    check(len(listed["feedback"]) == 3 and listed["up"] == 2 and listed["down"] == 1, "three, two up", listed)
    by_version = ok(client.get("/aip/agents/helper/feedback", params={"version": 2}, headers=VIEWER), "version 2's")
    check(len(by_version["feedback"]) == 2 and by_version["up"] == 1 and by_version["down"] == 1,
          "feedback reads per version", by_version)
    limited = ok(client.get("/aip/agents/helper/feedback", params={"limit": 1}, headers=VIEWER), "limit 1")
    check(len(limited["feedback"]) == 1 and limited["up"] + limited["down"] == 3, "the limit pages; counts are all", limited)
    ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": 0}, headers=VIEWER), "rating 0", 422)
    ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": 1, "comment": "x" * 2001}, headers=VIEWER),
       "a long comment", 422)
    ok(client.post("/aip/agents/runs/no-such-run/feedback", json={"rating": 1}, headers=VIEWER), "a missing run", 404)

    # Taking feedback back: only one's own, 404 with none, other projects read it as not found.
    ok(client.delete(f"/aip/agents/runs/{run_id}/feedback", headers=BETA), "beta cannot take it back", 404)
    ok(client.delete(f"/aip/agents/runs/{run_id}/feedback", headers=H),
       "the editor has none on this run, and cannot remove another person's", 404)
    still = ok(client.get(f"/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "untouched by the refusals")
    check(still["mine"]["rating"] == -1 and still["up"] == 1 and still["down"] == 1, "both still there", still)
    removed = ok(client.delete(f"/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "the viewer takes theirs back")
    check(removed["removed"] is True and removed["mine"] is None and removed["up"] == 1 and removed["down"] == 0,
          "the run's counts drop the removed thumbs down", removed)
    after = ok(client.get(f"/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "mine after removal")
    check(after["mine"] is None and after["up"] == 1 and after["down"] == 0, "mine is gone", after)
    seconds = ok(client.get(f"/aip/agents/runs/{run_id}/feedback", headers=SECOND), "the second person's")
    check(seconds["mine"]["rating"] == 1, "another person's feedback stays", seconds)
    ok(client.delete(f"/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "none left to remove", 404)
    ok(client.delete(f"/aip/agents/runs/{fresh_run['run_id']}/feedback", headers=VIEWER), "a run with none", 404)
    ok(client.delete("/aip/agents/runs/no-such-run/feedback", headers=VIEWER), "a missing run", 404)
    agent_counts = ok(client.get("/aip/agents/helper/feedback", headers=VIEWER), "the agent's counts after removal")
    check(len(agent_counts["feedback"]) == 2 and agent_counts["up"] == 2 and agent_counts["down"] == 0,
          "the agent's counts update", agent_counts)
    ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": -1}, headers=VIEWER), "rated again")
    ok(client.delete(f"/api/v1/aip/agents/runs/{run_id}/feedback", headers=BETA), "v1: beta reads it as missing", 404)
    ok(client.delete(f"/api/v1/aip/agents/runs/{run_id}/feedback", headers=VIEWER), "and removed through /api/v1")
    ok(client.post(f"/aip/agents/runs/{run_id}/feedback", json={"rating": -1}, headers=VIEWER), "rated once more")
    with SessionLocal() as db:
        from app import models_action
        events = [row.event_type for row in db.query(models_action.AuditLog)
                  .filter(models_action.AuditLog.subject_id == run_id,
                          models_action.AuditLog.event_type == "aip.agent.feedback_removed").all()]
        check(len(events) == 2, "each removal is audited", events)

    # --- 7. project scope and permissions -----------------------------------------------------------
    for method, path, body in (
        ("get", "/aip/agents/helper/versions", None),
        ("get", "/aip/agents/helper/versions/1", None),
        ("get", "/aip/agents/helper/versions/1/diff/2", None),
        ("post", "/aip/agents/helper/versions", {"note": "x"}),
        ("post", "/aip/agents/helper/versions/2/release", {"eval_suite_id": "passing"}),
        ("patch", "/aip/agents/helper", {"system_prompt": "beta was here"}),
        ("get", "/aip/agents/helper/feedback", None),
        ("get", f"/aip/agents/runs/{run_id}/feedback", None),
        ("post", f"/aip/agents/runs/{run_id}/feedback", {"rating": 1}),
        ("delete", f"/aip/agents/runs/{run_id}/feedback", None),
    ):
        kwargs = {"headers": BETA, **({"json": body} if body is not None else {})}
        ok(getattr(client, method)(path, **kwargs), f"beta {method} {path} reads as not found", 404)
    ok(client.get("/api/v1/aip/agents/helper/versions", headers=BETA), "and through /api/v1", 404)
    check(ok(client.get("/api/v1/aip/agents/helper/versions", headers=VIEWER), "v1 list")["current_version"] == 4,
          "the /api/v1 twin answers")
    ok(client.get("/aip/agents/beta_agent/versions", headers=BETA), "beta reads its own agent")
    ok(client.post("/aip/agents/helper/versions", json={}, headers=VIEWER), "a viewer cannot record", 403)
    ok(client.patch("/aip/agents/helper", json={"system_prompt": "viewer"}, headers=VIEWER), "a viewer cannot edit", 403)
    ok(client.post("/aip/agents/helper/versions/2/release", json={"eval_suite_id": "passing"}, headers=VIEWER),
       "a viewer cannot release", 403)
    with SessionLocal() as db:
        check(db.get(models.AgentDefinition, "helper").system_prompt == "Changed behind the routes.",
              "no refused caller changed the agent")
        check(db.query(agent_versions.AgentVersion).filter_by(agent_id="helper").count() == 4,
              "and no refused caller recorded a version")
finally:
    os.environ["AUTH_MODE"] = "local"

print(f"Agent versions verified: {passed} checks (versions on change, diff, lazy and drift versions, "
      "release gated on a passing model-mode run of that version, feedback replace and removal, project scope).")
