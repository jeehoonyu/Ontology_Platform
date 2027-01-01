"""Agents and Logic ask a real model through the gateway, with ontology tools (A1 of PLAN_AIP_ROUND_2026-12-25).

A fake OpenAI-compatible server runs in a thread on 127.0.0.1 and answers from a script: tool
calls first, then a final message. Against it:

- an agent's tool calls run as the caller (a project token without `view_sensitive`): another
  project's object, type and action read as not found, a masked property never reaches the
  model, and a sum over it is refused;
- `propose_action` leaves a PENDING approval request and the object unchanged;
- a provider without `external_calls_enabled` is never called (the server sees no request) and
  the agent keeps its keyword selection; an agent with no provider is answered exactly as before;
- the round, call and result-size caps hold;
- the answer comes back with citations, and the gateway records the run;
- a Logic "Use LLM" block that names a provider asks it, with tools only when the block asks.

Run:
  python oms/test_llm_tool_agents.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'llm_tools.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["FAKE_LLM_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import model_gateway, models, models_action  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    success = response.status_code == expect or (expect == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {json.dumps(payload, default=str)[:1500] if payload is not None else ''}"
    passed += 1


# --- the fake model -------------------------------------------------------------------------
class Fake:
    requests = []
    script = []
    loop = None  # when set, a function (body) -> response used once the script is empty


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def tool_message(*calls):
    return {"id": "chatcmpl-tools", "choices": [{"index": 0, "finish_reason": "tool_calls",
                                                 "message": {"role": "assistant", "content": None, "tool_calls": list(calls)}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def final_message(text):
    return {"id": "chatcmpl-final", "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 7}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        Fake.requests.append({"path": self.path, "auth": self.headers.get("authorization"), "body": body})
        if Fake.script:
            reply = Fake.script.pop(0)
        elif Fake.loop is not None:
            reply = Fake.loop(body)
        else:
            reply = final_message("(no script)")
        if reply == "FAIL":  # the provider breaks mid-run
            self.send_response(500)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
FAKE_URL = f"http://127.0.0.1:{server.server_address[1]}/v1"


def reset(script=None, loop=None):
    Fake.requests = []
    Fake.script = list(script or [])
    Fake.loop = loop


# --- fixture, built as the local administrator ------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "llm-org", "display_name": "LLM Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "llm-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "customer type")
ok(client.post("/object-types", json={"id": "note", "display_name": "Note", "project_id": "alpha",
                                      "properties": {"text": {"type": "string"}}}), "note type")
ok(client.post("/object-types", json={"id": "beta_secret", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")
SALARIES = [987651, 987652, 987653, 987654]
for i, salary in enumerate(SALARIES):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver", "salary": salary}}), f"customer {i}")
for i in range(60):
    ok(client.post("/objects", json={"id": f"note-{i}", "project_id": "alpha", "object_type_id": "note",
                                     "properties": {"text": "x" * 1000}}), f"note {i}")
ok(client.post("/objects", json={"id": "beta-1", "project_id": "beta", "object_type_id": "beta_secret",
                                 "properties": {"code": "BETA-TOP-SECRET"}}), "beta object")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer", "project_id": "alpha",
    "parameters": {"customer_id": {"type": "string", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"tier": "flagged"}}]},
}), "action type")
ok(client.post("/action-types", json={"id": "beta_action", "display_name": "Beta action", "project_id": "beta",
                                      "parameters": {}, "rules": {"object_mutations": []}}), "beta action")
ok(client.post("/ontology-functions", json={"id": "customer_count", "display_name": "Count customers", "kind": "compute",
                                            "object_type_id": "customer",
                                            "expression": {"type": "aggregate", "op": "count"}}), "function", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "fake", "project_id": "alpha", "display_name": "Fake model", "provider_type": "openai_compatible",
    "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY",
    "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}}), "provider", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "fake_off", "project_id": "alpha", "display_name": "Fake model, calls off", "provider_type": "openai_compatible",
    "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY", "configuration": {"default_model": "fake-model"}}), "provider off", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "fake_beta", "project_id": "beta", "display_name": "Beta's model", "provider_type": "openai_compatible",
    "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY",
    "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}}), "beta provider", 201)

for agent_id, actions in (("analyst", ["flag_customer"]), ("plain", []), ("off", []), ("looper", []), ("reader", [])):
    ok(client.post("/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": "alpha",
                                    "allowed_object_types": ["customer", "note"], "allowed_actions": actions}), f"agent {agent_id}")
ok(client.put("/aip/agents/analyst/tools", json={"tools": [], "retrieval": {"ontology": ["customer", "note"]},
                                                  "model_provider_id": "fake", "model_name": "fake-model"}), "analyst tools")
plain_tools = {"tools": [{"name": "customers", "type": "object_query", "object_type_id": "customer", "trigger": "customer"}],
               "retrieval": {"ontology": ["customer"]}}
cfg = ok(client.put("/aip/agents/plain/tools", json=plain_tools), "plain tools")
check(cfg["model_provider_id"] is None and cfg["model_name"] is None, "a configuration without a provider names none", cfg)
ok(client.put("/aip/agents/off/tools", json={**plain_tools, "model_provider_id": "fake_off"}), "off tools")
ok(client.put("/aip/agents/looper/tools", json={"tools": [], "model_provider_id": "fake"}), "looper tools")
ok(client.put("/aip/agents/reader/tools", json={"tools": [], "model_provider_id": "fake"}), "reader tools")
ok(client.put("/aip/agents/reader/tools", json={"tools": [], "model_provider_id": "fake_beta"}),
   "another project's provider reads as missing", 404)

ok(client.post("/logic-functions", json={"id": "ask_model", "display_name": "Ask", "project_id": "alpha", "blocks": [
    {"type": "llm", "provider_id": "fake", "model_name": "fake-model", "prompt": "$prompt", "output": "llm"}]}), "logic ask")
ok(client.post("/logic-functions", json={"id": "ask_model_tools", "display_name": "Ask with tools", "project_id": "alpha",
                                         "blocks": [{"type": "llm", "provider_id": "fake", "prompt": "$prompt",
                                                     "tools": True, "output": "llm"}]}), "logic ask tools")
ok(client.post("/logic-functions", json={"id": "ask_off", "display_name": "Ask off", "project_id": "alpha", "blocks": [
    {"type": "llm", "provider_id": "fake_off", "prompt": "$prompt", "output": "llm"}]}), "logic ask off")
ok(client.post("/logic-functions", json={"id": "echo", "display_name": "Echo", "project_id": "alpha", "blocks": [
    {"type": "llm", "mode": "echo", "prompt": "$prompt", "output": "llm"}]}), "logic echo")

# --- the caller: a project token for alpha without view_sensitive -----------------------------
ok(client.post("/admin/service-accounts", json={"id": "llm-bot", "display_name": "LLM bot", "organization_id": "llm-org"}),
   "service account", 201)
token = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "llm-bot", "scopes": [
    "project:alpha:view", "project:alpha:edit", "project:alpha:execute"]}), "token", 201)["token"]
H = {"Authorization": f"Bearer {token}"}

os.environ["AUTH_MODE"] = "oidc"
# The keyword agent's answer before any model ran, as the same caller.
reset()
baseline = ok(client.post("/aip/agents/plain/invoke", json={"prompt": "list customer rows"}, headers=H), "plain baseline")
check(baseline["answer"] == "Agent 'Plain' handled the request using 1 tool(s): customers. Retrieved 4 ontology object(s).",
      "the keyword agent answers from its template", baseline["answer"])

try:
    # --- 1. an agent with a provider asks it, with tools run as the caller --------------------
    reset([
        tool_message(
            tool_call("c1", "search_objects", {"object_type_id": "customer", "filters": {"tier": "gold"}}),
            tool_call("c2", "get_object", {"object_id": "beta-1"}),
            tool_call("c3", "search_objects", {"object_type_id": "beta_secret"}),
            tool_call("c4", "aggregate", {"object_type_id": "customer", "op": "sum", "field": "salary"}),
            tool_call("c5", "aggregate", {"object_type_id": "customer", "op": "count", "group_by": "tier"}),
            tool_call("c6", "search_objects", {"object_type_id": "customer", "filters": {"salary": 987651}}),
        ),
        tool_message(
            tool_call("c7", "propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-0"},
                                               "reason": "gold customer"}),
            tool_call("c8", "run_function", {"function_id": "customer_count"}),
            tool_call("c9", "propose_action", {"action_type_id": "beta_action", "parameters": {}}),
            tool_call("c10", "get_object", {"object_id": "cust-2"}),
            tool_call("c11", "search_objects", {"object_type_id": "note", "limit": 50}),
            tool_call("c12", "propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "***"}}),
        ),
        final_message("Two gold customers [cust-0] [cust-2]; I proposed flagging cust-0 for approval."),
    ])
    run = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "Which customers are gold?"}, headers=H), "analyst invoke")
    check(len(Fake.requests) == 3, "the model was asked three times", Fake.requests)
    first = Fake.requests[0]
    check(first["auth"] == "Bearer fake-key-for-tests", "the bearer comes from the provider's secret_ref", first["auth"])
    check(first["body"]["model"] == "fake-model", "the configured model is asked", first["body"]["model"])
    offered = sorted(tool["function"]["name"] for tool in first["body"]["tools"])
    # semantic_search is withheld: this project has no embedding model, so the tool could only fail.
    # The allowed action is a tool of its own too (it runs as propose_action, E1).
    check(offered == ["aggregate", "flag_customer", "get_object", "propose_action", "run_function", "search_around",
                      "search_objects"],
          "an agent with an allowed action is offered every tool but semantic_search (no embedding model)", offered)
    check(all(tool["type"] == "function" and isinstance(tool["function"]["parameters"], dict) for tool in first["body"]["tools"]),
          "tools go out as OpenAI function definitions with a JSON Schema")
    # What the platform wrote to the model: system, user and tool messages (the model's own
    # arguments are echoed back in assistant messages, and c6 names a salary on purpose).
    sent = json.dumps([m for request in Fake.requests for m in request["body"]["messages"] if m["role"] != "assistant"])
    check(not any(str(value) in sent for value in SALARIES), "no masked salary ever reached the model")
    check("BETA-TOP-SECRET" not in sent, "another project's value never reached the model")
    check('"***"' in sent or '\\"***\\"' in sent, "masked values reach the model as ***")
    calls = {call["tool_call_id"]: call for call in run["tool_calls"]}
    check(calls["c1"]["output"]["count"] == 2 and {row["id"] for row in calls["c1"]["output"]["rows"]} == {"cust-0", "cust-2"},
          "search_objects found the gold customers", calls["c1"])
    check(all(row["properties"]["salary"] == "***" for row in calls["c1"]["output"]["rows"]), "rows are masked", calls["c1"])
    check(calls["c2"]["output"].get("status") == 404 and calls["c2"]["policy_decision"] == "ERROR",
          "another project's object reads as not found", calls["c2"])
    check(calls["c3"]["output"].get("status") == 404, "another project's type reads as not found", calls["c3"])
    check(calls["c4"]["output"].get("status") == 403 and calls["c4"]["policy_decision"] == "DENIED",
          "a sum over a masked property is refused", calls["c4"])
    check({g["group"]: g["count"] for g in calls["c5"]["output"]["groups"]} == {"gold": 2, "silver": 2},
          "a grouped count works", calls["c5"])
    check(calls["c6"]["output"].get("status") == 403, "a filter on a masked property is refused", calls["c6"])
    proposal = calls["c7"]["output"]
    check(proposal["status"] == "PENDING" and proposal["executed"] is False and calls["c7"]["approval_gate"],
          "propose_action stages a pending approval", proposal)
    check(calls["c8"]["output"]["output"] == 4, "run_function counts the customers", calls["c8"])
    check(calls["c9"]["output"].get("status") == 404, "another project's action reads as not found", calls["c9"])
    check(calls["c10"]["output"]["properties"]["salary"] == "***", "get_object is masked", calls["c10"])
    check(calls["c12"]["output"].get("status") == 403, "a masked value cannot be proposed back as ***", calls["c12"])
    note_result = next(m for m in Fake.requests[2]["body"]["messages"] if m.get("tool_call_id") == "c11")["content"]
    check(len(note_result.encode()) <= 16_000 and json.loads(note_result).get("truncated") is True,
          "a large tool result is cut to 16 KB and still parses", len(note_result))
    check(run["answer"].startswith("Two gold customers"), "the final message is the answer", run["answer"])
    cited = {(c["type"], c["id"]) for c in run["citations"]}
    check({("ontology_object", "cust-0"), ("ontology_object", "cust-2"), ("ontology_function", "customer_count"),
           ("approval_request", proposal["approval_request_id"])} <= cited, "citations name objects, function and proposal", cited)
    check(len(run["proposed_actions"]) == 1 and run["proposed_actions"][0]["approval_request_id"] == proposal["approval_request_id"],
          "the run lists the one proposal", run["proposed_actions"])
    check(run["llm"]["used"] and run["llm"]["provider_id"] == "fake" and run["llm"]["stopped"] == "answered",
          "the run says which model answered", run["llm"])
    check(run["policy_summary"]["direct_mutations"] == 0 and run["policy_summary"]["decision"] == "DENIED",
          "nothing was mutated directly; the denials are counted", run["policy_summary"])

    db = SessionLocal()
    approval = db.get(models_action.ApprovalRequest, proposal["approval_request_id"])
    check(approval is not None and approval.status == "PENDING" and approval.project_id == "alpha"
          and approval.requester == "llm-bot", "the approval request is pending in alpha, requested by the caller",
          approval and approval.__dict__)
    check(db.get(models.ObjectInstance, "cust-0").properties["tier"] == "gold", "the object is unchanged")
    check(db.query(models_action.ApprovalRequest).filter(models_action.ApprovalRequest.project_id == "beta").count() == 0,
          "no proposal reached beta")
    db.close()
    runs = ok(client.get("/models/gateway/runs", params={"project_id": "alpha"}, headers=H), "gateway runs")["runs"]
    gateway_run = next(r for r in runs if r["id"] == run["llm"]["gateway_run_id"])
    check(gateway_run["status"] == "SUCCEEDED" and len(gateway_run["output"]["tool_calls"]) == 12
          and gateway_run["usage"].get("prompt_tokens") == 40, "the gateway recorded the run, its calls and usage", gateway_run)
    check("result" not in json.dumps(gateway_run["output"]["tool_calls"]), "the run record keeps no tool results")
    stored = ok(client.get("/approvals", params={"project_id": "alpha", "status": "PENDING"}, headers=H), "approvals")
    check(any(a["id"] == proposal["approval_request_id"] for a in stored["approvals"]), "the proposal is in the approvals inbox")

    # --- 2. a cleared administrator still sends no sensitive value to an external model -------
    os.environ["AUTH_MODE"] = "local"
    reset([tool_message(tool_call("a1", "get_object", {"object_id": "cust-1"})), final_message("done")])
    admin_run = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "show cust-1"}), "admin invoke")
    check(str(SALARIES[1]) not in json.dumps([r["body"] for r in Fake.requests]) and '"***"' in json.dumps(admin_run["tool_calls"]),
          "a cleared caller's sensitive values do not go to an external model by default")
    check(admin_run["llm"]["sensitive_context"] == "masked", "the run says the context was masked", admin_run["llm"])
    os.environ["AUTH_MODE"] = "oidc"

    # --- 3. a provider that does not call out is never called --------------------------------
    reset([final_message("must not be used")])
    off = ok(client.post("/aip/agents/off/invoke", json={"prompt": "list customer rows"}, headers=H), "off invoke")
    check(Fake.requests == [], "a provider without external_calls_enabled is never called", Fake.requests)
    check(off["llm"]["used"] is False and "external_calls_enabled" in off["llm"]["reason"], "the run says why", off["llm"])
    check(off["answer"].startswith("Agent 'Off' handled the request using 1 tool(s): customers"),
          "the agent keeps its keyword selection", off["answer"])
    ok(client.post("/logic-functions/ask_off/run", json={"inputs": {"prompt": "hi"}}, headers=H), "logic off")
    check(Fake.requests == [], "a Logic block's provider without external calls is never called")

    # --- 4. an agent without a provider is answered exactly as before -------------------------
    reset()
    plain = ok(client.post("/aip/agents/plain/invoke", json={"prompt": "list customer rows"}, headers=H), "plain invoke")
    check(Fake.requests == [] and "llm" not in plain and "citations" not in plain, "no model and no new keys", plain)
    strip = lambda r: {k: v for k, v in r.items() if k not in {"run_id", "created_at"}}  # noqa: E731
    base = strip(baseline)
    mine = strip(plain)
    for row in base["tool_calls"] + mine["tool_calls"]:
        row.pop("duration_ms", None)
    check(sorted(base) == sorted(mine) and base["answer"] == mine["answer"] and base["policy_summary"] == mine["policy_summary"],
          "the keyword answer is unchanged", {"before": base, "after": mine})

    # --- 5. the caps ---------------------------------------------------------------------------
    counter = {"n": 0}

    def five_calls(body):
        counter["n"] += 1
        return tool_message(*[tool_call(f"l{counter['n']}-{i}", "search_objects", {"object_type_id": "customer", "limit": 1})
                              for i in range(5)])
    reset(loop=five_calls)
    capped = ok(client.post("/aip/agents/looper/invoke", json={"prompt": "loop"}, headers=H), "looper invoke")
    executed = [c for c in capped["tool_calls"] if c["policy_decision"] != "DENIED"]
    check(len(executed) == 20, "at most 20 tool calls run", len(executed))
    check(len(Fake.requests) <= 6 and capped["llm"]["stopped"] == "max_tool_calls",
          "the loop stopped at the call cap", {"requests": len(Fake.requests), "llm": capped["llm"]})
    check("tools" not in Fake.requests[-1]["body"], "no tools are offered once the call cap is reached")
    check(offered_reader := sorted(t["function"]["name"] for t in Fake.requests[0]["body"]["tools"]),
          "tools offered to an agent with no action")
    check("propose_action" not in offered_reader, "an agent that names no action may not propose one", offered_reader)

    def one_call(body):
        counter["n"] += 1
        return tool_message(tool_call(f"r{counter['n']}", "aggregate", {"object_type_id": "customer"}))
    reset(loop=one_call)
    rounds = ok(client.post("/aip/agents/looper/invoke", json={"prompt": "loop"}, headers=H), "rounds invoke")
    check(len(Fake.requests) == 6 and rounds["llm"]["rounds"] == 6 and rounds["llm"]["stopped"] == "max_rounds",
          "at most 6 rounds", {"requests": len(Fake.requests), "llm": rounds["llm"]})
    check(len(rounds["tool_calls"]) == 5, "five rounds ran tools; the sixth answered", len(rounds["tool_calls"]))
    last, earlier = Fake.requests[-1]["body"], Fake.requests[-2]["body"]
    check("tools" not in last and last["messages"][-1] == {"role": "user", "content": model_gateway.TOOLS_SPENT_NOTE}
          and earlier["messages"][-1]["role"] == "tool",
          "the last round says the tools are spent; the rounds before end with the tool results", last["messages"][-1])

    # --- 6. a Logic "Use LLM" block that names a provider ------------------------------------
    reset([final_message("Logic answer")])
    logic = ok(client.post("/logic-functions/ask_model/run", json={"inputs": {"prompt": "Summarize"}}, headers=H), "logic run")
    check(logic["status"] == "SUCCESS" and logic["outputs"]["llm"]["response"] == "Logic answer"
          and logic["outputs"]["llm"]["mode"] == "provider", "the block answers from the provider", logic)
    check(len(Fake.requests) == 1 and "tools" not in Fake.requests[0]["body"]
          and Fake.requests[0]["body"]["messages"][-1]["content"] == "Summarize", "no tools unless the block asks", Fake.requests)
    reset([tool_message(tool_call("g1", "aggregate", {"object_type_id": "customer"}),
                        tool_call("g2", "propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-1"}})),
           final_message("There are 4 customers.")])
    logic = ok(client.post("/logic-functions/ask_model_tools/run", json={"inputs": {"prompt": "How many?"}}, headers=H), "logic tools")
    offered_logic = sorted(t["function"]["name"] for t in Fake.requests[0]["body"]["tools"])
    check(offered_logic == ["aggregate", "get_object", "run_function", "search_around", "search_objects"],
          "tools: true offers the read tools only (semantic_search only with an embedding model)", offered_logic)
    llm = logic["outputs"]["llm"]
    check(llm["response"] == "There are 4 customers." and llm["tool_calls"][0]["citations"] == [{"type": "object_type", "id": "customer"}]
          and llm["tool_calls"][1]["is_error"], "the block ran its read tool and could not propose", llm)
    reset()
    echo = ok(client.post("/logic-functions/echo/run", json={"inputs": {"prompt": "same as before"}}, headers=H), "logic echo")
    check(echo["outputs"]["llm"] == {"mode": "echo", "prompt": "same as before", "response": "same as before"} and Fake.requests == [],
          "a block without a provider is the deterministic stand-in, as before", echo)

    # --- 7. review finding 6: a provider failure keeps the proposals the run lists -----------
    reset([tool_message(tool_call("f1", "propose_action", {"action_type_id": "flag_customer",
                                                            "parameters": {"customer_id": "cust-3"}})), "FAIL"])
    failed = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "flag cust-3"}, headers=H), "invoke that fails", 502)
    failed_run_id = failed["detail"]["run_id"]
    runs = ok(client.get("/models/gateway/runs", params={"project_id": "alpha"}, headers=H), "gateway runs")["runs"]
    failed_run = next(r for r in runs if r["id"] == failed_run_id)
    listed = [c.get("approval_request_id") for c in failed_run["output"]["tool_calls"] if c["name"] == "propose_action"]
    db = SessionLocal()
    kept = [db.get(models_action.ApprovalRequest, approval_id) for approval_id in listed if approval_id]
    db.close()
    check(failed_run["status"] == "FAILED" and len(listed) == 1 and len(kept) == 1 and kept[0] is not None
          and kept[0].status == "PENDING", "the failed run lists the proposal it made, and that request exists",
          failed_run["output"])

    # --- 8. eval grading stays deterministic unless it opts in ---------------------------------
    reset([final_message("graded answer")])
    graded = ok(client.post("/aip/evals/grade-logic", json={
        "logic_function_id": "ask_model", "cases": [{"id": "c", "inputs": {"prompt": "Grade me"},
                                                     "graders": [{"type": "exact_match", "path": "outputs.llm.response",
                                                                  "expected": "Grade me"}]}]}, headers=H), "grade logic")
    check(Fake.requests == [] and graded["metrics"]["passed"] == 1,
          "grading answers a provider block deterministically and calls no model", graded)
    opted = ok(client.post("/aip/evals/grade-logic", json={
        "logic_function_id": "ask_model", "use_models": True,
        "cases": [{"id": "c", "inputs": {"prompt": "Grade me"},
                   "graders": [{"type": "exact_match", "path": "outputs.llm.response", "expected": "graded answer"}]}]},
        headers=H), "grade logic with models")
    check(len(Fake.requests) == 1 and opted["metrics"]["passed"] == 1, "an eval that opts in calls the model", opted)

    # --- 9. review finding 9: a raw-context run is stored without raw filter values, group keys
    #        or aggregate values, and its answer is hidden from readers who are not cleared --------
    os.environ["AUTH_MODE"] = "local"
    ok(client.post("/models/gateway/providers", json={
        "id": "fake_raw", "project_id": "alpha", "display_name": "Fake model, raw context",
        "provider_type": "openai_compatible", "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY",
        "policy": {"allow_sensitive_context": True},
        "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}}), "raw-context provider", 201)
    ok(client.post("/agents", json={"id": "rawreader", "display_name": "Raw reader", "project_id": "alpha",
                                    "allowed_object_types": ["customer"], "allowed_actions": []}), "agent rawreader")
    ok(client.put("/aip/agents/rawreader/tools", json={"tools": [], "model_provider_id": "fake_raw"}), "rawreader tools")
    reset([tool_message(
        tool_call("s1", "search_objects", {"object_type_id": "customer", "filters": {"salary": SALARIES[0]}}),
        tool_call("s2", "aggregate", {"object_type_id": "customer", "op": "sum", "field": "salary", "group_by": "salary"}),
        tool_call("s3", "aggregate", {"object_type_id": "customer", "op": "count", "group_by": "tier"})),
        final_message(f"The top salary is {SALARIES[3]}.")])
    raw_run = ok(client.post("/aip/agents/rawreader/invoke", json={"prompt": "salaries"}), "cleared admin invoke")
    check(str(SALARIES[3]) in json.dumps([r["body"] for r in Fake.requests]),
          "allow_sensitive_context sends a cleared caller's raw values, as configured")
    check(raw_run["llm"]["sensitive_context"] == "raw", "the run says the context was raw", raw_run["llm"])
    db = SessionLocal()
    from app import aip_agents  # noqa: E402
    stored_row = db.get(aip_agents.AgentToolRun, raw_run["run_id"])
    # Rows keep their properties: the read path masks them for each reader (cleared readers see them).
    stored_text = json.dumps([{**c, "output": {k: v for k, v in (c["output"] or {}).items() if k != "rows"}}
                              for c in stored_row.tool_calls])
    db.close()
    check(all(str(salary) not in stored_text for salary in SALARIES),
          "the stored tool calls hold no raw salary in filters, group keys or sums", stored_text[:1500])
    by_tier = next(c for c in stored_row.tool_calls if c["tool_call_id"] == "s3")
    check(sorted(g["group"] for g in by_tier["output"]["groups"]) == ["gold", "silver"],
          "a group key on a property that is not sensitive is kept", by_tier["output"])
    os.environ["AUTH_MODE"] = "oidc"
    listed = ok(client.get("/aip/agents/rawreader/runs", headers=H), "an uncleared reader lists the runs")
    seen = next(r for r in (listed if isinstance(listed, list) else listed.get("runs", [])) if r["run_id"] == raw_run["run_id"])
    check(all(str(salary) not in json.dumps(seen) for salary in SALARIES) and seen["answer"].startswith("[hidden"),
          "an uncleared reader does not see the answer of a raw-context run", seen["answer"])
finally:
    os.environ["AUTH_MODE"] = "local"
    server.shutdown()

print(f"LLM tool agents verified: {passed} checks passed.")
