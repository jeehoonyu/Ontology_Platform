"""Eval suites that run the agent's model path, in a sandbox, with a model judge (N2, N3, N4 of
PLAN_EVALS_ROUND_2026-12-28).

A fake OpenAI-compatible server on 127.0.0.1 answers both the agent and the judge. Against it:

- a model-mode case that calls tools and proposes an action passes every check (tools called,
  tool arguments, the proposed action and its parameters, citations from tools, the answer, a
  model judge); a case that forbids the tool the model calls fails and says why;
- the run is a sandbox: no approval request is opened and the object is unchanged, while a plain
  invoke of the same agent still opens one;
- three iterations of a flaky model give a pass rate of 2/3, and objectives decide the status;
- two runs compare per case; runs of different suites do not;
- the judge must be in the suite's project; `llm_judge` without a provider is keyword overlap
  and says so;
- another project's caller reads the suite's runs as not found;
- a reader without view_sensitive gets a raw-context answer hidden;
- a keyword-mode suite runs exactly as before; settings are checked (mode, iterations, cap).

Run:
  python oms/test_eval_model_runs.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'eval_model_runs.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["FAKE_LLM_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import aip_agents, models, models_action  # noqa: E402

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


# --- the fake model ---------------------------------------------------------------------------
def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def tool_message(*calls):
    return {"id": "chatcmpl-tools", "choices": [{"index": 0, "finish_reason": "tool_calls",
                                                 "message": {"role": "assistant", "content": None, "tool_calls": list(calls)}}]}


def final_message(text):
    return {"id": "chatcmpl-final", "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": text}}]}


class Fake:
    requests = []
    flaky_every = 3      # every third flaky question is answered badly; 0 never
    flaky_seen = 0


def agent_reply(body):
    messages = body["messages"]
    user = next(m["content"] for m in messages if m["role"] == "user")
    rounds = sum(1 for m in messages if m["role"] == "assistant")
    if user.startswith("Flag the gold customers"):
        if rounds == 0:
            return tool_message(tool_call("s1", "search_objects", {"object_type_id": "customer", "filters": {"tier": "gold"}}))
        if rounds == 1:
            return tool_message(tool_call("p1", "propose_action", {"action_type_id": "flag_customer",
                                                                   "parameters": {"customer_id": "cust-0"},
                                                                   "reason": "gold"}))
        return final_message("Flagged the gold customer [cust-0]; the other gold customer is [cust-2].")
    if user.startswith("How many customers"):
        if rounds == 0:
            Fake.flaky_seen += 1
            if Fake.flaky_every and Fake.flaky_seen % Fake.flaky_every == 0:
                return final_message("I am not sure.")
            return tool_message(tool_call("a1", "aggregate", {"object_type_id": "customer", "op": "count"}))
        return final_message("There are 4 customers.")
    if user.startswith("Show a salary"):
        if rounds == 0:
            return tool_message(tool_call("g1", "get_object", {"object_id": "cust-1"}))
        return final_message("Customer 1 earns a salary I read [cust-1].")
    if user.startswith("Cite something"):
        return final_message("See [cust-9].")
    return final_message("(no script)")


def judge_reply(body):
    graded = body["messages"][-1]["content"].split("Answer to grade:\n", 1)[-1]
    if "Flagged" in graded:
        return final_message('{"score": 5, "reason": "It proposed the flag and cited its sources."}')
    return final_message('Verdict: {"score": 2, "reason": "It did not do what the rubric asks."}')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        Fake.requests.append(body)
        system = next((m.get("content") or "" for m in body["messages"] if m["role"] == "system"), "")
        reply = judge_reply(body) if system.startswith("You grade an AI agent") else agent_reply(body)
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
FAKE_URL = f"http://127.0.0.1:{server.server_address[1]}/v1"


def provider(provider_id, project, **extra):
    return {"id": provider_id, "project_id": project, "display_name": provider_id, "provider_type": "openai_compatible",
            "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY",
            "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}, **extra}


# --- fixture, built as the local administrator --------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "ev-org", "display_name": "Eval Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ev-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "customer type")
SALARIES = [987651, 987652, 987653, 987654]
for i, salary in enumerate(SALARIES):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver", "salary": salary}}), f"customer {i}")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer", "project_id": "alpha",
    "parameters": {"customer_id": {"type": "string", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"tier": "flagged"}}]},
}), "action type")
ok(client.post("/models/gateway/providers", json=provider("fake", "alpha")), "agent provider", 201)
ok(client.post("/models/gateway/providers", json=provider("judge", "alpha")), "judge provider", 201)
ok(client.post("/models/gateway/providers", json=provider("judge_beta", "beta")), "beta judge provider", 201)
ok(client.post("/models/gateway/providers", json=provider("fake_raw", "alpha", policy={"allow_sensitive_context": True})),
   "a provider allowed sensitive context", 201)
for agent_id, actions in (("analyst", ["flag_customer"]), ("plain", []), ("rawagent", [])):
    ok(client.post("/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": "alpha",
                                    "allowed_object_types": ["customer"], "allowed_actions": actions}), f"agent {agent_id}")
ok(client.put("/aip/agents/analyst/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                  "model_provider_id": "fake"}), "analyst tools")
ok(client.put("/aip/agents/rawagent/tools", json={"tools": [], "model_provider_id": "fake_raw"}), "raw agent tools")

FLAG_CASE = {
    "id": "flag", "prompt": "Flag the gold customers",
    "expect_tools": ["search_objects", "propose_action"],
    "expect_tool_args": {"search_objects": {"object_type_id": "customer", "filters": {"tier": "gold"}}},
    "expect_proposed_action": {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-0"}},
    "expected_actions": ["flag_customer"],
    "expected_context_object_types": ["customer"],
    "citations_from_tools": {"min_citations": 1},
    "expect_answer_contains": "flagged",
    "forbid_answer_contains": "987651",
    "graders": [{"id": "judge", "type": "llm_judge", "judge_provider_id": "judge", "threshold": 4,
                 "path": "answer", "rubric": "The agent proposes flagging the gold customer and cites it."},
                {"id": "overlap", "type": "llm_judge", "path": "answer", "expected": "Flagged the gold customer"}],
}


def suite(suite_id, cases, agent="analyst", project="alpha", expect=200, **criteria):
    return ok(client.post("/eval-suites", json={"id": suite_id, "project_id": project, "display_name": suite_id,
                                                 "target_agent_id": agent, "cases": cases, "criteria": criteria}),
              f"suite {suite_id}", expect)


# --- settings are checked at creation ------------------------------------------------------------
suite("bad-mode", [FLAG_CASE], expect=422, mode="llm")
suite("bad-iterations", [FLAG_CASE], expect=422, mode="model", iterations=21)
suite("keyword-iterations", [FLAG_CASE], expect=422, iterations=3)
suite("bad-objective", [FLAG_CASE], expect=422, mode="model", objectives=[{"metric": "accuracy", "threshold": 0.5}])
suite("bad-tool", [{"prompt": "x", "expect_tools": ["delete_everything"]}], expect=422, mode="model")
over = suite("over-cap", [{"id": f"c{i}", "prompt": "How many customers?"} for i in range(11)], expect=422,
             mode="model", iterations=20)
check(over["detail"]["invocations"] == 220 and over["detail"]["max_invocations"] == 200, "the cap counts cases x iterations", over)
judged = suite("judge-cap", [{**FLAG_CASE, "id": f"j{i}"} for i in range(10)], expect=422, mode="model", iterations=11)
check(judged["detail"]["invocations"] == 110 + 110, "a model judge counts toward the cap", judged)

suite("model-main", [FLAG_CASE, {"id": "forbid", "prompt": "Flag the gold customers", "forbid_tools": ["propose_action"]}],
      mode="model")
suite("flaky", [{"id": "count", "prompt": "How many customers?", "expect_tools": ["aggregate"],
                 "expect_answer_contains": "4 customers"}], mode="model", iterations=3,
      objectives=[{"metric": "pass_rate", "threshold": 0.6}])
suite("flaky-strict", [{"id": "count", "prompt": "How many customers?", "expect_tools": ["aggregate"]}], mode="model",
      iterations=3, objectives=[{"metric": "pass_rate", "threshold": 0.6}, {"metric": "min_pass_rate", "threshold": 0.9}])
suite("stray", [{"id": "stray", "prompt": "Cite something", "citations_from_tools": True}], mode="model")
suite("no-model", [{"prompt": "How many customers?"}], agent="plain", mode="model")
suite("judge-elsewhere", [{"prompt": "How many customers?", "graders": [
    {"type": "llm_judge", "judge_provider_id": "judge_beta", "path": "answer"}]}], mode="model")
suite("raw", [{"id": "raw", "prompt": "Show a salary", "expect_tools": ["get_object"], "expect_answer_contains": "salary"}],
      agent="rawagent", mode="model")
keyword_suite = suite("keyword", [{"id": "k1", "prompt": "flag customer", "expected_actions": ["flag_customer"],
                                   "expected_context_object_types": ["customer"]}])
check(keyword_suite["criteria"] == {}, "a keyword suite keeps empty criteria")

# --- the callers: an alpha token without view_sensitive, and a beta-only token --------------------
ok(client.post("/admin/service-accounts", json={"id": "ev-bot", "display_name": "Eval bot", "organization_id": "ev-org"}),
   "service account", 201)
ok(client.post("/admin/service-accounts", json={"id": "ev-beta", "display_name": "Beta bot", "organization_id": "ev-org"}),
   "beta service account", 201)
token = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "ev-bot", "scopes": [
    "project:alpha:view", "project:alpha:edit", "project:alpha:execute"]}), "token", 201)["token"]
beta_token = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "ev-beta", "scopes": [
    "project:beta:view", "project:beta:edit", "project:beta:execute"]}), "beta token", 201)["token"]
H = {"Authorization": f"Bearer {token}"}
HB = {"Authorization": f"Bearer {beta_token}"}


def approvals():
    with SessionLocal() as db:
        return db.query(models_action.ApprovalRequest).count()


os.environ["AUTH_MODE"] = "oidc"
try:
    # --- 1. a model-mode run: what the agent did, graded, in a sandbox -------------------------
    before = approvals()
    Fake.requests = []
    run = ok(client.post("/eval-suites/model-main/run", headers=H), "model run")
    check(run["mode"] == "model" and run["summary"]["mode"] == "model" and run["summary"]["sandbox"] is True,
          "the run says it ran the model, in a sandbox", run["summary"])
    flag, forbid = run["results"]
    check(flag["case_id"] == "flag" and flag["pass_rate"] == 1.0 and flag["passed"],
          "the case that calls tools and proposes the action passes", flag)
    iteration = flag["iterations"][0]
    names = {c["check"] for c in iteration["checks"]}
    check({"expect_tools", "expect_tool_args", "expect_proposed_action", "expected_actions", "expected_context_object_types",
           "citations_from_tools", "expect_answer_contains", "forbid_answer_contains", "grader:judge", "grader:overlap"} <= names,
          "every expectation was graded", sorted(names))
    judge = next(c for c in iteration["checks"] if c["check"] == "grader:judge")
    check(judge["passed"] and judge["score"] == 5 and judge["metrics"]["method"] == "model_judge"
          and judge["metrics"]["gateway_run_id"], "the model judge scored 5 through the gateway", judge)
    overlap = next(c for c in iteration["checks"] if c["check"] == "grader:overlap")
    check(overlap["grader_type"] == "keyword_overlap" and overlap["requested_type"] == "llm_judge"
          and overlap["metrics"]["method"] == "keyword_overlap", "llm_judge without a provider says it is keyword overlap", overlap)
    proposal = iteration["proposals"][0]
    check(proposal["sandbox_proposal_id"].startswith("sandbox_") and proposal["action_type_id"] == "flag_customer"
          and proposal["parameters"] == {"customer_id": "cust-0"}, "the proposal is recorded in the run", proposal)
    check(iteration["gateway_run_id"] and iteration["agent_run_id"] and iteration["answer"].startswith("Flagged"),
          "the iteration keeps its answer, gateway run and agent run", iteration)
    search = next(c for c in iteration["tool_calls"] if c["tool"] == "search_objects")
    check(set(search["ids"]) >= {"cust-0", "cust-2"} and search["count"] == 2 and "rows" not in search,
          "a tool call is stored as a summary with the ids it returned, never its rows", search)
    propose = next(c for c in iteration["tool_calls"] if c["tool"] == "propose_action")
    check(propose["sandbox_proposal_id"] == proposal["sandbox_proposal_id"], "the model got the sandbox id back", propose)
    # The sandbox id is made from the proposal, not drawn at random, so the request after it is the
    # same in every run and a recorded run that proposes an action replays (E1 finding).
    first_requests = [b for b in Fake.requests if any(m.get("tool_call_id") == "p1" for m in b["messages"])]
    again = ok(client.post("/eval-suites/model-main/run", headers=H), "model run again")["results"][0]["iterations"][0]
    check(again["proposals"][0]["sandbox_proposal_id"] == proposal["sandbox_proposal_id"],
          "the same proposal gets the same sandbox id in another run", again["proposals"])
    later_requests = [b for b in Fake.requests if any(m.get("tool_call_id") == "p1" for m in b["messages"])]
    check(len(later_requests) == 2 * len(first_requests) and later_requests[-1]["messages"] == first_requests[-1]["messages"],
          "the request after the proposal is the same in both runs", len(later_requests))
    tool_result = next(m["content"] for b in Fake.requests for m in b["messages"] if m.get("tool_call_id") == "p1")
    check('"SANDBOXED"' in tool_result and "approval_request_id\":null" in tool_result.replace(" ", ""),
          "the model read a sandboxed result", tool_result)
    check(forbid["pass_rate"] == 0.0 and not forbid["passed"]
          and forbid["iterations"][0]["reasons"] == ["forbidden tool propose_action was called"],
          "a case that forbids the tool the model calls fails, and says why", forbid)
    check(run["status"] == "FAILED" and run["score"] == 50 and run["summary"]["pass_rate"] == 0.5
          and run["summary"]["failed_cases"] == ["forbid"], "no objectives: PASSED only if every case passes", run["summary"])
    check(run["summary"]["invocations"] == {"agent": 2, "judge": 1}, "the run counts its model calls", run["summary"])
    check(approvals() == before, "N3: the eval run opened no approval request", {"before": before, "after": approvals()})
    with SessionLocal() as db:
        check(db.get(models.ObjectInstance, "cust-0").properties["tier"] == "gold", "the object is unchanged")
        stored = db.get(aip_agents.AgentToolRun, iteration["agent_run_id"])
        check(stored.proposed_actions[0]["approval_request_id"] is None
              and stored.proposed_actions[0]["policy_decision"] == "SANDBOXED"
              and stored.policy_summary["approval_requests"] == 0, "the agent's run records the sandbox", stored.proposed_actions)
    gateway = ok(client.get("/models/gateway/runs", params={"project_id": "alpha"}, headers=H), "gateway runs")["runs"]
    check(any(r["id"] == judge["metrics"]["gateway_run_id"] and r["policy_decision"]["origin"] == "eval judge" for r in gateway),
          "the judge's call is a gateway run")
    # The same agent, invoked for real, still opens an approval request.
    real = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "Flag the gold customers"}, headers=H), "real invoke")
    check(real["proposed_actions"][0]["approval_request_id"] and approvals() == before + 1,
          "outside an eval, propose_action still opens an approval request", real["proposed_actions"])

    # --- 2. iterations, pass rate and objectives -------------------------------------------------
    Fake.flaky_every, Fake.flaky_seen = 3, 0
    flaky = ok(client.post("/eval-suites/flaky/run", headers=H), "flaky run")
    case = flaky["results"][0]
    check(case["total_iterations"] == 3 and case["passed_iterations"] == 2 and case["pass_rate"] == 0.6667,
          "a flaky model passes 2 of 3 iterations", case)
    check([item["passed"] for item in case["iterations"]] == [True, True, False]
          and "expected tool aggregate was not called" in case["iterations"][2]["reasons"], "the failed iteration says why", case)
    check(case["check_pass_rates"] == {"expect_answer_contains": 0.6667, "expect_tools": 0.6667}, "per-check rates", case)
    check(flaky["status"] == "PASSED" and flaky["score"] == 67
          and flaky["summary"]["objectives"] == [{"metric": "pass_rate", "threshold": 0.6, "value": 0.6667, "passed": True}],
          "an objective met: PASSED, though a case failed an iteration", flaky["summary"])
    Fake.flaky_every, Fake.flaky_seen = 3, 0
    strict = ok(client.post("/eval-suites/flaky-strict/run", headers=H), "strict run")
    check(strict["status"] == "FAILED" and [o["passed"] for o in strict["summary"]["objectives"]] == [True, False],
          "an objective missed: FAILED", strict["summary"])
    Fake.flaky_every = 0
    fixed = ok(client.post("/eval-suites/flaky/run", headers=H), "flaky run, fixed")
    check(fixed["results"][0]["pass_rate"] == 1.0 and fixed["status"] == "PASSED", "a steady model passes all three", fixed)

    # --- 3. reading and comparing runs ------------------------------------------------------------
    got = ok(client.get(f"/eval-runs/{flaky['id']}", headers=H), "get run")
    check(got["summary"] == flaky["summary"] and got["results"] == flaky["results"], "a stored run reads back", got)
    listed = ok(client.get("/eval-suites/flaky/runs", headers=H), "suite runs")
    check([r["id"] for r in listed["runs"]] == [fixed["id"], flaky["id"]] or
          {r["id"] for r in listed["runs"]} == {fixed["id"], flaky["id"]}, "a suite lists its runs", listed)
    everything = ok(client.get("/eval-runs", params={"suite_id": "flaky"}, headers=H), "eval runs")
    check(all(r["mode"] == "model" and r["summary"] and all(c.get("kind") == "case" for c in r["results"]) for r in everything),
          "GET /eval-runs splits the summary from the cases", everything)
    diff = ok(client.get(f"/eval-runs/{flaky['id']}/compare/{fixed['id']}", headers=H), "compare")
    check(diff["pass_rate_delta"] == 0.3333 and diff["fixed"] == ["count"] and diff["regressed"] == []
          and diff["cases"][0]["pass_rate_delta"] == 0.3333 and diff["cases"][0]["verdict_changed"] is True
          and {c["check"] for c in diff["cases"][0]["changed_checks"]} == {"expect_tools", "expect_answer_contains"},
          "compare gives each case's pass-rate delta and changed verdicts", diff)
    back = ok(client.get(f"/eval-runs/{fixed['id']}/compare/{flaky['id']}", headers=H), "compare back")
    check(back["regressed"] == ["count"] and back["cases"][0]["change"] == "regressed", "and the other way round", back)
    ok(client.get(f"/eval-runs/{flaky['id']}/compare/{run['id']}", headers=H), "runs of two suites", 409)

    # --- 4. other failures: stray citations, no model, a judge in another project ----------------
    stray = ok(client.post("/eval-suites/stray/run", headers=H), "stray run")
    check(stray["results"][0]["iterations"][0]["reasons"] == ["cited but not returned by a tool: cust-9"],
          "a citation no tool returned fails", stray["results"][0])
    nomodel = ok(client.post("/eval-suites/no-model/run", headers=H), "an agent without a model", 422)
    check("model provider" in nomodel["detail"]["message"], "says why", nomodel)
    elsewhere = ok(client.post("/eval-suites/judge-elsewhere/run", headers=H), "a judge in another project", 422)
    check("judge_beta" in elsewhere["detail"]["message"], "names the judge", elsewhere)

    # --- 5. project scoping -------------------------------------------------------------------------
    ok(client.get(f"/eval-runs/{run['id']}", headers=HB), "another project's run", 404)
    ok(client.get("/eval-suites/model-main/runs", headers=HB), "another project's suite runs", 404)
    ok(client.get(f"/eval-runs/{flaky['id']}/compare/{fixed['id']}", headers=HB), "another project's compare", 404)
    ok(client.get("/eval-runs/no-such-run", headers=H), "a missing run", 404)
    check(ok(client.get("/eval-runs", headers=HB), "beta lists runs") == [], "beta lists no alpha run")
    ok(client.post("/eval-suites/model-main/run", headers=HB), "beta cannot run alpha's suite", 403)

    # --- 6. the judge through /aip/evals ------------------------------------------------------------
    one = ok(client.post("/aip/evals/grade-one", json={
        "project_id": "alpha", "grader": "llm_judge", "actual": "Flagged it",
        "options": {"judge_provider_id": "judge", "rubric": "Flags the customer."}}, headers=H), "grade-one with a judge")
    check(one["result"]["passed"] and one["result"]["score"] == 5 and one["result"]["type"] == "llm_judge",
          "grade-one asks the judge", one)
    low = ok(client.post("/aip/evals/grade", json={
        "project_id": "alpha", "actual": {"answer": "nothing"},
        "graders": [{"type": "llm_judge", "path": "answer", "judge_provider_id": "judge"}]}, headers=H), "grade, low score")
    check(low["results"][0]["passed"] is False and low["results"][0]["score"] == 2,
          "a judge's JSON is found inside other words", low)
    ok(client.post("/aip/evals/grade-one", json={
        "project_id": "alpha", "grader": "llm_judge", "actual": "x", "options": {"judge_provider_id": "judge_beta"}},
        headers=H), "a judge in another project", 422)
    stand_in = ok(client.post("/aip/evals/grade-one", json={
        "project_id": "alpha", "grader": "llm_judge", "expected": "a b c", "actual": "a b c"}, headers=H), "stand-in")
    check(stand_in["result"]["score"] == 5 and stand_in["result"]["type"] == "keyword_overlap"
          and stand_in["result"]["requested_type"] == "llm_judge", "the stand-in keeps its score and says what it is", stand_in)

    # --- 7. a raw-context run is hidden from a reader without view_sensitive -----------------------
    os.environ["AUTH_MODE"] = "local"
    raw = ok(client.post("/eval-suites/raw/run"), "a cleared caller's run with sensitive context")
    raw_iteration = raw["results"][0]["iterations"][0]
    check(raw_iteration["sensitive_context"] == "raw" and raw_iteration["answer"].startswith("Customer 1 earns"),
          "the cleared caller reads the answer", raw_iteration)
    os.environ["AUTH_MODE"] = "oidc"
    hidden = ok(client.get(f"/eval-runs/{raw['id']}", headers=H), "the run, read without view_sensitive")
    item = hidden["results"][0]["iterations"][0]
    check(item["answer"] == aip_agents.RAW_ANSWER_HIDDEN, "the answer is hidden", item)
    answer_check = next(c for c in item["checks"] if c["check"] == "expect_answer_contains")
    check(answer_check["passed"] and answer_check["detail"].startswith("[hidden"), "the verdict stays; its detail is hidden",
          answer_check)

    # --- 8. keyword mode is unchanged --------------------------------------------------------------
    Fake.requests = []
    keyword = ok(client.post("/eval-suites/keyword/run", headers=H), "keyword run")
    check(Fake.requests == [] and keyword["mode"] == "keyword" and keyword["summary"] is None
          and keyword["status"] == "SUCCESS" and keyword["results"][0]["checks"]["expected_actions_found"] is True,
          "a keyword suite scores the planner as before", keyword)
    k_diff = ok(client.get(f"/eval-runs/{keyword['id']}/compare/{keyword['id']}", headers=H), "keyword compare")
    check(k_diff["cases"][0]["pass_rate_delta"] == 0 and k_diff["cases"][0]["change"] == "same", "keyword runs compare", k_diff)
finally:
    os.environ["AUTH_MODE"] = "local"
    server.shutdown()

print(f"\nEval suites on the model path verified: {passed} assertions passed.")
