"""Review findings 4 and 7, and the approval ids of a failed turn, of F1 (docs/PLAN_EVALS_ROUND_2026-12-28.md).

4. A gateway run that sent sensitive values raw (a cleared caller, a provider with
   `allow_sensitive_context`) holds the model's answer, which may quote them: `GET
   /models/gateway/runs` hides it from a reader without `view_sensitive`. A Logic "Use LLM" block
   labels such a run "raw", as an agent's run is labelled, not "none".
7. Tool calls a model asks for past the cap are not each recorded and answered: the run keeps the
   calls that ran and one entry saying how many were not run.
-  A turn whose provider fails after a proposal was made answers 502 with the proposal's
   approval request id, so the caller can find it.

A fake OpenAI-compatible server on 127.0.0.1 answers from a script.

Run from oms/:  python test_model_gateway_review_fixes.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'gateway_review_fixes.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["FAKE_GATEWAY_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, models_action, production_auth  # noqa: E402
from app import model_gateway  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expected=200):
    global passed
    success = response.status_code == expected or (expected == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: {response.status_code} {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {json.dumps(detail, default=str)[:1500] if detail is not None else ''}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


class Fake:
    requests = []
    script = []


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def tool_message(*calls):
    return {"id": "chatcmpl-tools", "choices": [{"index": 0, "finish_reason": "tool_calls",
                                                 "message": {"role": "assistant", "content": None, "tool_calls": list(calls)}}]}


def final_message(text):
    return {"id": "chatcmpl-final", "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": text}}]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        Fake.requests.append(body)
        reply = Fake.script.pop(0) if Fake.script else final_message("(no script)")
        if reply == "FAIL":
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


def reset(script):
    Fake.requests = []
    Fake.script = list(script)


ORG = "gw-org"
ADMIN = production_auth.Principal("gw-admin", "Admin", None, ["administrator"], ["*"], organization_id=ORG, project_ids=["*"])
CLEARED = production_auth.Principal("gw-cleared", "Cleared", None, ["operator"],
                                    ["view", "edit", "execute", "view_sensitive"], organization_id=ORG, project_ids=["alpha"])
VIEWER = production_auth.Principal("gw-viewer", "Viewer", None, ["viewer"], ["view"], organization_id=ORG, project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Gateway org"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": ORG, "display_name": "alpha"}), "project", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "customer type")
for i in range(3):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer",
                                     "properties": {"name": f"Customer {i}", "salary": 777000 + i}}), f"customer {i}")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer", "project_id": "alpha",
    "parameters": {"customer_id": {"type": "string", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"name": "flagged"}}]},
}), "action type")
ok(client.post("/models/gateway/providers", json={
    "id": "raw_model", "project_id": "alpha", "display_name": "Model allowed sensitive context",
    "provider_type": "openai_compatible", "base_url": FAKE_URL, "secret_ref": "FAKE_GATEWAY_KEY",
    "policy": {"allow_sensitive_context": True},
    "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}}), "provider", 201)
ok(client.post("/agents", json={"id": "analyst", "display_name": "Analyst", "project_id": "alpha",
                                "allowed_object_types": ["customer"], "allowed_actions": ["flag_customer"]}), "agent")
ok(client.put("/aip/agents/analyst/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                  "model_provider_id": "raw_model"}), "agent tools")
ok(client.post("/logic-functions", json={"id": "ask", "display_name": "Ask", "project_id": "alpha", "blocks": [
    {"type": "llm", "provider_id": "raw_model", "prompt": "$prompt", "output": "llm"}]}), "logic function")


def runs_as(principal):
    use(principal)
    return {row["id"]: row for row in ok(client.get("/models/gateway/runs?project_id=alpha"), "list gateway runs")["runs"]}


try:
    # --- 4. an agent's raw run: its answer is hidden from a reader without view_sensitive ---------
    use(CLEARED)
    reset([tool_message(tool_call("c1", "get_object", {"object_id": "cust-1"})), final_message("Customer 1 earns 777001.")])
    answered = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "What does customer 1 earn?"}), "invoke as cleared")
    run_id = answered["llm"]["gateway_run_id"]
    check(answered["llm"]["sensitive_context"] == "raw", "the agent's run is raw", answered["llm"])
    seen = json.dumps(Fake.requests[1])
    check("777001" in seen, "the cleared caller's provider read the raw value (allow_sensitive_context)")
    viewer_run = runs_as(VIEWER)[run_id]
    check(viewer_run["output"]["content"] == model_gateway.RAW_ANSWER_HIDDEN and "777001" not in json.dumps(viewer_run),
          "a reader without view_sensitive does not read the raw answer", viewer_run)
    check(viewer_run["output"]["tool_calls"][0]["arguments"] == "***", "nor the arguments the model sent", viewer_run["output"])
    cleared_run = runs_as(CLEARED)[run_id]
    check(cleared_run["output"]["content"] == "Customer 1 earns 777001.", "a cleared reader reads it", cleared_run["output"])

    # --- 4. a Logic block's run is labelled raw, and hidden the same way --------------------------
    use(CLEARED)
    reset([final_message("Logic read 777002.")])
    logic = ok(client.post("/logic-functions/ask/run", json={"inputs": {"prompt": "Customer 2 earns 777002"}}), "run logic")
    llm = logic["outputs"]["llm"]
    check(llm["response"] == "Logic read 777002." and llm["sensitive_context"] == "raw",
          "the Logic block says its model may have read raw values", llm)
    logic_run = runs_as(VIEWER)[llm["gateway_run_id"]]
    check(logic_run["policy_decision"]["sensitive_context"] == "raw", "the Logic run is labelled raw, not none",
          logic_run["policy_decision"])
    check(logic_run["output"]["content"] == model_gateway.RAW_ANSWER_HIDDEN and "777002" not in json.dumps(logic_run["output"]),
          "its answer is hidden from a reader without view_sensitive", logic_run["output"])

    # --- 7. calls past the cap: one entry, not one per call ---------------------------------------
    use(CLEARED)
    many = [tool_call(f"m{i}", "search_objects", {"object_type_id": "customer", "limit": 1}) for i in range(25)]
    reset([tool_message(*many), final_message("done")])
    capped = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "search a lot"}), "a round of 25 calls")
    calls = capped["tool_calls"]
    ran = [call for call in calls if call["tool"] == "search_objects"]
    noted = [call for call in calls if call["tool"] == model_gateway.SKIPPED_CALLS_NAME]
    check(len(ran) == 20 and len(noted) == 1 and len(calls) == 21, "20 calls run and one entry notes the rest",
          [call["tool"] for call in calls])
    check(noted[0]["output"]["skipped_calls"] == 5 and noted[0]["policy_decision"] == "DENIED",
          "the entry says five were not run", noted[0])
    check(capped["llm"]["stopped"] == "max_tool_calls", "the run says it stopped at the cap", capped["llm"])
    follow_up = Fake.requests[1]["messages"]
    assistant = [m for m in follow_up if m["role"] == "assistant"][-1]
    answers = [m for m in follow_up if m["role"] == "tool"]
    check(len(assistant["tool_calls"]) == 20 and len(answers) == 20,
          "the model is sent back only the calls that ran, each with its answer",
          {"calls": len(assistant["tool_calls"]), "answers": len(answers)})
    with SessionLocal() as db:
        stored = db.get(model_gateway.ModelGatewayRun, capped["llm"]["gateway_run_id"])
        check(len(stored.output["tool_calls"]) == 21, "the gateway run records 21 entries", len(stored.output["tool_calls"]))

    # --- a provider that fails after a proposal: the 502 names the waiting approval ---------------
    use(CLEARED)
    reset([tool_message(tool_call("p1", "propose_action", {"action_type_id": "flag_customer",
                                                           "parameters": {"customer_id": "cust-0"}, "reason": "test"})),
           "FAIL"])
    failed = ok(client.post("/aip/agents/analyst/invoke", json={"prompt": "flag customer 0"}), "a turn whose model fails", 502)
    ids = failed["detail"].get("approval_request_ids")
    check(isinstance(ids, list) and len(ids) == 1, "the 502 names the approval request the turn made", failed)
    check(list(failed["detail"])[:3] == ["message", "run_id", "approval_request_ids"],
          "the ids come before the error's text, so a client that keeps only the start reads them", list(failed["detail"]))
    with SessionLocal() as db:
        approval = db.get(models_action.ApprovalRequest, ids[0])
        check(approval is not None and approval.status == "PENDING" and approval.project_id == "alpha",
              "it is pending in the project", approval and approval.status)
        check(db.get(models.ObjectInstance, "cust-0").properties["name"] == "Customer 0", "and nothing changed")
finally:
    app.dependency_overrides.clear()
    server.shutdown()

print(f"Model gateway review fixes verified: {passed} checks passed.")
