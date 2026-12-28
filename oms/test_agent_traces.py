"""Agent run traces and "save as eval case" (G2 of PLAN_EVALS_ROUND_2026-12-28).

A fake OpenAI-compatible server on 127.0.0.1 answers the agent, with token usage on each reply.
Against it:

- a model run over three rounds (two tools and a failing one in round 1, a proposal in round 2,
  the answer in round 3) reads back as one ordered trace: request, each round with its tokens,
  finish reason and time, each tool call with its arguments, time and a summary of ids and counts
  (never rows), the proposal after its call, the answer, the error, totals and the gateway run;
- a reader without view_sensitive reads a raw-context run's answer, tool arguments and error
  texts hidden, and no sensitive value anywhere in the trace; a cleared reader reads them;
- a keyword run's trace has no model rounds and no gateway run;
- another project's caller reads a run as not found; the compact run list is bounded;
- a run saved as a case of a model-mode suite holds the tools it called, its proposal and
  `citations_from_tools`, and the suite's next run passes it; the trace of that eval iteration
  shows its proposal sandboxed;
- saving is refused for a run that reads masked (a filter on a sensitive property, or a raw run
  read by an uncleared caller), a keyword run, a keyword suite, a suite of another agent or
  project, a taken case id, and a caller without edit.

Run:
  python oms/test_agent_traces.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'agent_traces.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["FAKE_LLM_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app import aip_agents  # noqa: E402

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


def reply(message, finish, round_number):
    return {"id": f"chatcmpl-{round_number}", "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 100 * round_number, "completion_tokens": 10 * round_number,
                      "total_tokens": 110 * round_number}}


def tools(round_number, *calls):
    return reply({"role": "assistant", "content": None, "tool_calls": list(calls)}, "tool_calls", round_number)


def final(text, round_number):
    return reply({"role": "assistant", "content": text}, "stop", round_number)


def agent_reply(body):
    messages = body["messages"]
    user = next(m["content"] for m in messages if m["role"] == "user")
    rounds = sum(1 for m in messages if m["role"] == "assistant")
    if user.startswith("Flag the gold customers"):
        if rounds == 0:
            return tools(1, tool_call("s1", "search_objects", {"object_type_id": "customer", "filters": {"tier": "gold"}}),
                         tool_call("a1", "aggregate", {"object_type_id": "customer", "op": "count"}),
                         tool_call("g1", "get_object", {"object_id": "nope"}))
        if rounds == 1:
            return tools(2, tool_call("p1", "propose_action", {"action_type_id": "flag_customer",
                                                               "parameters": {"customer_id": "cust-0"}, "reason": "gold"}))
        return final("Flagged the gold customer [cust-0]; the other gold customer is [cust-2].", 3)
    if user.startswith("Find the rich"):
        if rounds == 0:
            return tools(1, tool_call("r1", "search_objects", {"object_type_id": "customer",
                                                               "filters": {"salary": 987651}}))
        return final("One customer [cust-0].", 2)
    if user.startswith("Show a salary"):
        if rounds == 0:
            return tools(1, tool_call("g1", "get_object", {"object_id": "cust-1"}),
                         tool_call("g2", "get_object", {"object_id": "missing-987652"}))
        return final("Customer 1 earns 987652 [cust-1].", 2)
    return final("(no script)", 1)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        data = json.dumps(agent_reply(json.loads(self.rfile.read(length) or b"{}"))).encode()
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
ok(client.post("/tenancy/organizations", json={"id": "tr-org", "display_name": "Trace Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "tr-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "type")
SALARIES = [987651, 987652, 987653, 987654]
for i, salary in enumerate(SALARIES):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver", "salary": salary}}), f"customer {i}")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer", "project_id": "alpha",
    "parameters": {"customer_id": {"type": "string", "required": True}},
    "rules": {"requires_approval": True,
              "object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"tier": "flagged"}}]},
}), "action type")
ok(client.post("/models/gateway/providers", json=provider("fake", "alpha")), "provider", 201)
ok(client.post("/models/gateway/providers", json=provider("fake_raw", "alpha", policy={"allow_sensitive_context": True})),
   "a provider allowed sensitive context", 201)
for agent_id, actions in (("analyst", ["flag_customer"]), ("other", []), ("rawagent", []), ("kw", ["flag_customer"])):
    ok(client.post("/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": "alpha",
                                    "allowed_object_types": ["customer"], "allowed_actions": actions}), f"agent {agent_id}")
ok(client.put("/aip/agents/analyst/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                  "model_provider_id": "fake"}), "analyst tools")
ok(client.put("/aip/agents/other/tools", json={"tools": [], "model_provider_id": "fake"}), "other tools")
ok(client.put("/aip/agents/rawagent/tools", json={"tools": [], "model_provider_id": "fake_raw"}), "raw agent tools")
ok(client.put("/aip/agents/kw/tools", json={"tools": [
    {"name": "customers", "type": "object_query", "object_type_id": "customer", "trigger": "customers"},
    {"name": "flag", "type": "action", "action_type_id": "flag_customer", "trigger": "flag"}]}), "keyword tools")


def suite(suite_id, cases, agent="analyst", project="alpha", **criteria):
    return ok(client.post("/eval-suites", json={"id": suite_id, "project_id": project, "display_name": suite_id,
                                                 "target_agent_id": agent, "cases": cases, "criteria": criteria}),
              f"suite {suite_id}")


SEED = {"id": "seed", "prompt": "Flag the gold customers", "expect_tools": ["search_objects"]}
suite("kept", [SEED], mode="model")
suite("other-agent", [SEED], agent="other", mode="model")
suite("keyword-suite", [{"id": "k1", "prompt": "flag customer", "expected_actions": ["flag_customer"]}])
suite("raw-suite", [{"id": "r", "prompt": "Show a salary"}], agent="rawagent", mode="model")
ok(client.post("/agents", json={"id": "beta-agent", "display_name": "Beta", "project_id": "beta",
                                "allowed_object_types": [], "allowed_actions": []}), "beta agent")
suite("beta-suite", [{"id": "b", "prompt": "x"}], agent="beta-agent", project="beta", mode="model")

# Runs made by the cleared local administrator.
flag_run = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "Flag the gold customers"}), "model run")
rich_run = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "Find the rich"}), "a filter on salary")
raw_run = ok(client.post("/aip/agents/rawagent/invoke", json={"prompt": "Show a salary"}), "raw-context run")
# Cleared and allowed, the filter on salary runs; the run stores its value masked all the same.
raw_rich_run = ok(client.post("/aip/agents/rawagent/invoke", json={"prompt": "Find the rich"}), "a raw filter on salary")
kw_run = ok(client.post("/aip/agents/kw/invoke", json={"prompt": "list customers and flag one",
                                                        "parameters": {"customer_id": "cust-0"}}), "keyword run")
check(raw_run["policy_summary"]["model"]["sensitive_context"] == "raw", "the raw run read raw values", raw_run["policy_summary"])
check("llm" not in kw_run or not kw_run["llm"].get("used"), "the keyword agent used no model", kw_run.get("llm"))

# --- the callers ---------------------------------------------------------------------------------
for account in ("tr-bot", "tr-viewer", "tr-beta"):
    ok(client.post("/admin/service-accounts", json={"id": account, "display_name": account, "organization_id": "tr-org"}),
       f"service account {account}", 201)


def token(account, scopes):
    return {"Authorization": "Bearer " + ok(client.post("/admin/tokens", json={
        "principal_type": "service_account", "principal_id": account, "scopes": scopes}), f"token {account}", 201)["token"]}


H = token("tr-bot", ["project:alpha:view", "project:alpha:edit", "project:alpha:execute"])
HV = token("tr-viewer", ["project:alpha:view"])
HB = token("tr-beta", ["project:beta:view", "project:beta:edit", "project:beta:execute"])

os.environ["AUTH_MODE"] = "oidc"
try:
    # --- 1. a model run's trace ------------------------------------------------------------------
    trace = ok(client.get(f"/aip/agents/runs/{flag_run['run_id']}/trace", headers=H), "trace")
    kinds = [step["kind"] for step in trace["steps"]]
    check(kinds == ["request", "model_round", "tool_call", "tool_call", "tool_call", "model_round", "tool_call",
                    "proposal", "model_round", "answer"], "the steps come in order", kinds)
    check([step["seq"] for step in trace["steps"]] == list(range(1, len(kinds) + 1)), "each step has its place")
    request = trace["steps"][0]
    check(request["prompt"] == "Flag the gold customers" and request["agent_id"] == "analyst"
          and request["agent_name"] == "Analyst" and request["mode"] == "model" and request["provider_id"] == "fake"
          and request["model_name"] == "fake-model" and request["sensitive_context"] == "masked"
          and request["retrieval"]["object_types"] == ["customer"], "the request", request)
    rounds = [step for step in trace["steps"] if step["kind"] == "model_round"]
    check([r["round"] for r in rounds] == [1, 2, 3] and [r["finish_reason"] for r in rounds] == ["tool_calls", "tool_calls", "stop"],
          "three rounds and how each ended", rounds)
    check([r["tokens"] for r in rounds] == [{"input": 100 * n, "output": 10 * n, "total": 110 * n} for n in (1, 2, 3)],
          "each round's tokens", rounds)
    check(rounds[0]["requested_tool_calls"] == 3 and rounds[0]["ran_tool_calls"] == 3
          and rounds[0]["tool_calls"] == ["search_objects", "aggregate", "get_object"]
          and rounds[1]["tool_calls"] == ["propose_action"] and rounds[2]["requested_tool_calls"] == 0,
          "the tools each round asked for", rounds)
    check(all(isinstance(r["duration_ms"], int) and r["finished_at"] for r in rounds), "each round's time", rounds)
    calls = [step for step in trace["steps"] if step["kind"] == "tool_call"]
    search, aggregate, failing, propose = calls
    check(search["round"] == 1 and search["name"] == "search_objects" and search["tool_call_id"] == "s1"
          and search["arguments"] == {"object_type_id": "customer", "filters": {"tier": "gold"}}
          and search["duration_ms"] >= 1 and search["is_error"] is False, "a tool call", search)
    check(set(search["result"]["ids"]) == {"cust-0", "cust-2"} and search["result"]["count"] == 2
          and search["result"]["row_count"] == 2 and "rows" not in search["result"], "its result as ids and counts", search)
    check(aggregate["result"]["value"] == 4 and aggregate["result"]["op"] == "count", "an aggregate's value", aggregate)
    check(failing["is_error"] and failing["result"]["status"] == 404 and failing["result"]["error"]
          and failing["round"] == 1, "a failing call says why", failing)
    check(propose["round"] == 2 and propose["result"]["approval_request_id"], "the proposing call", propose)
    proposal = trace["steps"][kinds.index("proposal")]
    check(proposal["action_type_id"] == "flag_customer" and proposal["parameters"] == {"customer_id": "cust-0"}
          and proposal["approval_request_id"] == propose["result"]["approval_request_id"]
          and proposal["sandboxed"] is False and proposal["tool_call_id"] == "p1", "the proposal follows its call", proposal)
    answer = trace["steps"][-1]
    check(answer["text"].startswith("Flagged") and answer["hidden"] is False and "cust-0" in answer["citations"],
          "the answer", answer)
    check(trace["errors"] == [{"kind": "tool_error", "round": 1, "tool": "get_object", "tool_call_id": "g1",
                               "status": 404, "message": failing["result"]["error"]}], "the errors", trace["errors"])
    totals = trace["totals"]
    check(totals["rounds"] == 3 and totals["tool_calls"] == 4 and totals["errors"] == 1 and totals["proposals"] == 1
          and totals["tokens"] == {"input": 600, "output": 60, "total": 660} and totals["stopped"] == "answered"
          and isinstance(totals["wall_time_ms"], int) and isinstance(totals["model_time_ms"], int)
          and totals["tool_time_ms"] >= 4 and totals["wall_time_seconds"] is not None, "the totals", totals)
    gateway_id = flag_run["policy_summary"]["model"]["gateway_run_id"]
    check(trace["gateway_run_id"] == gateway_id and trace["gateway_run"]["id"] == gateway_id
          and trace["gateway_run"]["status"] == "SUCCEEDED" and trace["gateway_run"]["provider_id"] == "fake",
          "the gateway run", trace["gateway_run"])
    check(trace["hidden"] is False and trace["policy_decision"] == "APPROVAL_REQUIRED", "nothing hidden", trace)
    gateway = ok(client.get("/models/gateway/runs", params={"project_id": "alpha"}, headers=H), "gateway runs")["runs"]
    stored = next(r for r in gateway if r["id"] == gateway_id)
    check([c["round"] for c in stored["output"]["tool_calls"]] == [1, 1, 1, 2]
          and all("usage" in e and "duration_ms" in e for e in stored["trace"] if e.get("round")),
          "the gateway run keeps each call's round and each round's time and tokens", stored)
    # A run from before calls kept their round reads the same (the rounds are rebuilt).
    from app.database import SessionLocal
    from app import model_gateway
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayRun, gateway_id)
        row.output = {**row.output, "tool_calls": [{k: v for k, v in c.items() if k != "round"} for c in row.output["tool_calls"]]}
        db.commit()
    rebuilt = ok(client.get(f"/aip/agents/runs/{flag_run['run_id']}/trace", headers=H), "trace, rounds rebuilt")
    check([s["kind"] for s in rebuilt["steps"]] == kinds
          and [s["round"] for s in rebuilt["steps"] if s["kind"] == "tool_call"] == [1, 1, 1, 2],
          "older calls are placed in their rounds", rebuilt["steps"])

    # --- 2. masking ------------------------------------------------------------------------------
    hidden = ok(client.get(f"/aip/agents/runs/{raw_run['run_id']}/trace", headers=H), "raw run, uncleared")
    text = json.dumps(hidden)
    check(hidden["hidden"] is True and hidden["answer"] == aip_agents.RAW_ANSWER_HIDDEN
          and hidden["steps"][-1]["text"] == aip_agents.RAW_ANSWER_HIDDEN, "the answer is hidden", hidden["answer"])
    raw_calls = [s for s in hidden["steps"] if s["kind"] == "tool_call"]
    check(all(s["arguments"] == "***" for s in raw_calls) and raw_calls[1]["is_error"]
          and raw_calls[1]["result"]["error"].startswith("[hidden"), "arguments and error texts are hidden", raw_calls)
    check(not any(str(salary) in text for salary in SALARIES), "no sensitive value anywhere in the trace", text[:2000])
    os.environ["AUTH_MODE"] = "local"
    cleared = ok(client.get(f"/aip/agents/runs/{raw_run['run_id']}/trace"), "raw run, cleared")
    os.environ["AUTH_MODE"] = "oidc"
    check(cleared["hidden"] is False and "987652" in cleared["answer"]
          and cleared["steps"][1]["kind"] == "model_round"
          and [s["arguments"] for s in cleared["steps"] if s["kind"] == "tool_call"][0] == {"object_id": "cust-1"},
          "a cleared reader reads the answer and arguments", cleared)
    rich = ok(client.get(f"/aip/agents/runs/{rich_run['run_id']}/trace", headers=H), "a masked filter")
    rich_call = next(s for s in rich["steps"] if s["kind"] == "tool_call")
    check(rich_call["arguments"]["filters"] == {"salary": "***"} and "987651" not in json.dumps(rich),
          "a filter value on a sensitive property reads masked", rich_call)

    # --- 3. a keyword run ------------------------------------------------------------------------
    keyword = ok(client.get(f"/aip/agents/runs/{kw_run['run_id']}/trace", headers=H), "keyword trace")
    k_kinds = [s["kind"] for s in keyword["steps"]]
    check(keyword["mode"] == "keyword" and "model_round" not in k_kinds and keyword["gateway_run"] is None
          and keyword["gateway_run_id"] is None and keyword["totals"]["rounds"] == 0 and keyword["totals"]["tokens"] is None,
          "a keyword run has no model rounds", keyword)
    check(k_kinds == ["request", "tool_call", "tool_call", "proposal", "answer"], "its steps", k_kinds)
    check(keyword["request"]["parameters"] == {"customer_id": "cust-0"} and keyword["steps"][1]["round"] is None
          and keyword["steps"][1]["result"]["count"] == 4 and "rows" not in keyword["steps"][1]["result"]
          and "987651" not in json.dumps(keyword), "its tool calls, summarized and masked", keyword["steps"][1])
    check(keyword["proposals"][0]["action_type_id"] == "flag_customer" and keyword["proposals"][0]["approval_request_id"],
          "its proposal", keyword["proposals"])

    # --- 4. scoping and the run list ----------------------------------------------------------------
    ok(client.get(f"/aip/agents/runs/{flag_run['run_id']}/trace", headers=HB), "another project's run", 404)
    ok(client.get("/aip/agents/runs/no-such-run/trace", headers=H), "a missing run", 404)
    ok(client.get(f"/aip/agents/runs/{flag_run['run_id']}/trace", headers=HV), "a viewer reads the trace")
    listed = ok(client.get("/aip/agents/analyst/runs/summary", params={"limit": 5}, headers=H), "run summaries")
    check([r["run_id"] for r in listed["runs"]][:2] == [rich_run["run_id"], flag_run["run_id"]]
          or {r["run_id"] for r in listed["runs"]} == {rich_run["run_id"], flag_run["run_id"]},
          "an agent's runs, newest first", listed)
    line = next(r for r in listed["runs"] if r["run_id"] == flag_run["run_id"])
    check(line == {"run_id": flag_run["run_id"], "agent_version": 1, "prompt_preview": "Flag the gold customers",
                   "created_at": flag_run["created_at"], "mode": "model", "model_name": "fake-model", "rounds": 3,
                   "tool_call_count": 4, "proposal_count": 1, "error": True, "decision": "APPROVAL_REQUIRED",
                   "sensitive_context": "masked", "answer_hidden": False, "gateway_run_id": gateway_id},
          "one line per run", line)
    raw_lines = ok(client.get("/aip/agents/rawagent/runs/summary", headers=H), "raw summaries")["runs"]
    check(all(item["answer_hidden"] and item["sensitive_context"] == "raw" for item in raw_lines) and len(raw_lines) == 2,
          "a raw run's line says its answer is hidden from this reader", raw_lines)
    ok(client.get("/aip/agents/analyst/runs/summary", params={"limit": 201}, headers=H), "the list is bounded", 422)
    ok(client.get("/aip/agents/analyst/runs/summary", headers=HB), "another project's agent", 403)
    one = ok(client.get("/aip/agents/kw/runs/summary", params={"limit": 1}, headers=H), "keyword summaries")
    check(one["runs"][0]["mode"] == "keyword" and one["runs"][0]["tool_call_count"] == 2, "a keyword line", one)

    # --- 5. save as eval case --------------------------------------------------------------------------
    saved = ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={
        "suite_id": "kept", "expect": {"tools": True, "proposed_action": True, "answer_contains": ["flagged"]}},
        headers=H), "save as case", 201)
    case = saved["case"]
    check(case == {"id": f"run-{flag_run['run_id'][:12]}", "prompt": "Flag the gold customers",
                   "expect_tools": ["search_objects", "aggregate", "propose_action"],
                   "expect_proposed_action": {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-0"}},
                   "expect_answer_contains": ["flagged"], "citations_from_tools": True,
                   "source_run_id": flag_run["run_id"]} and saved["case_count"] == 2, "the case", saved)
    with_args = ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={
        "suite_id": "kept", "case_id": "with-args", "expect": {"tool_args": True, "proposed_action": False}},
        headers=H), "save with tool arguments", 201)["case"]
    check(with_args["expect_tool_args"] == [
        {"tool": "search_objects", "args": {"object_type_id": "customer", "filters": {"tier": "gold"}}},
        {"tool": "aggregate", "args": {"object_type_id": "customer", "op": "count"}}]
        and "expect_proposed_action" not in with_args, "tool arguments, when asked", with_args)
    run = ok(client.post("/eval-suites/kept/run", headers=H), "the suite runs")
    results = {r["case_id"]: r for r in run["results"]}
    check(results[case["id"]]["passed"] and results["with-args"]["passed"] and run["status"] == "PASSED",
          "the saved cases pass the next model-mode run", run)
    iteration = results[case["id"]]["iterations"][0]
    sandboxed = ok(client.get(f"/aip/agents/runs/{iteration['agent_run_id']}/trace", headers=H), "an eval iteration's trace")
    check(sandboxed["proposals"][0]["sandboxed"] is True and sandboxed["proposals"][0]["approval_request_id"] is None
          and sandboxed["proposals"][0]["sandbox_proposal_id"].startswith("sandbox_")
          and sandboxed["gateway_run_id"] == iteration["gateway_run_id"], "an eval run's proposal reads sandboxed",
          sandboxed["proposals"])
    suites = ok(client.get("/eval-suites", params={"project_id": "alpha"}, headers=H), "suites")
    check(len(next(s for s in suites if s["id"] == "kept")["cases"]) == 3, "the suite holds the cases", suites)

    # --- 6. refusals ------------------------------------------------------------------------------------
    taken = ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "kept"}, headers=H),
               "the same run again", 409)
    check(taken["detail"]["case_id"] == case["id"], "a taken case id", taken)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "kept", "case_id": "seed"},
                   headers=H), "a seeded case id", 409)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "other-agent"}, headers=H),
       "a suite of another agent", 409)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "beta-suite"}, headers=H),
       "a suite the caller cannot see", 404)
    os.environ["AUTH_MODE"] = "local"
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "beta-suite"}),
       "a suite in another project", 409)
    os.environ["AUTH_MODE"] = "oidc"
    keyword_suite = ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "keyword-suite"},
                                   headers=H), "a keyword suite", 422)
    check("model-mode" in keyword_suite["detail"]["message"], "says why", keyword_suite)
    ok(client.post(f"/aip/agents/runs/{kw_run['run_id']}/eval-case", json={"suite_id": "kept"}, headers=H),
       "a keyword run", 409)  # kw is another agent than the suite's
    os.environ["AUTH_MODE"] = "local"
    kw_suite = suite("kw-suite", [{"id": "k", "prompt": "x"}], agent="kw", mode="model")
    os.environ["AUTH_MODE"] = "oidc"
    refused = ok(client.post(f"/aip/agents/runs/{kw_run['run_id']}/eval-case", json={"suite_id": kw_suite["id"]},
                             headers=H), "a keyword run, its own agent's suite", 422)
    check("only a model run" in refused["detail"]["message"], "says why", refused)
    os.environ["AUTH_MODE"] = "local"
    masked = ok(client.post(f"/aip/agents/runs/{raw_rich_run['run_id']}/eval-case", json={
        "suite_id": "raw-suite", "expect": {"tool_args": True}}), "a stored filter value reads masked, even cleared", 422)
    check(masked["detail"]["masked"] == ["tool arguments"], "names what reads masked", masked)
    plain = ok(client.post(f"/aip/agents/runs/{raw_rich_run['run_id']}/eval-case", json={"suite_id": "raw-suite"}),
               "the same run without its arguments", 201)["case"]
    check(plain["expect_tools"] == ["search_objects"] and "expect_tool_args" not in plain, "keeps the tools", plain)
    os.environ["AUTH_MODE"] = "oidc"
    raw_masked = ok(client.post(f"/aip/agents/runs/{raw_run['run_id']}/eval-case", json={
        "suite_id": "raw-suite", "expect": {"tool_args": True}}, headers=H), "a raw run, read uncleared", 422)
    check(raw_masked["detail"]["masked"] == ["tool arguments"], "its arguments read masked", raw_masked)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "kept", "case_id": "v"},
                   headers=HV), "a viewer cannot save", 403)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "kept", "case_id": "b"},
                   headers=HB), "another project's caller", 404)
    ok(client.post(f"/aip/agents/runs/{flag_run['run_id']}/eval-case", json={"suite_id": "kept", "expect": {"x": 1}},
                   headers=H), "an unknown expectation", 422)
    suites = ok(client.get("/eval-suites", params={"project_id": "alpha"}, headers=H), "suites after refusals")
    check(len(next(s for s in suites if s["id"] == "kept")["cases"]) == 3, "refusals added nothing", suites)
finally:
    os.environ["AUTH_MODE"] = "local"
    server.shutdown()

print(f"\nAgent run traces and save-as-case verified: {passed} assertions passed.")
