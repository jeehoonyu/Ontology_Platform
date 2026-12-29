"""What the first real-model eval taught the agent path (E1 of PLAN_EVALS_ROUND_2026-12-28).

Small open models on Ollama (qwen2.5 1.5B, llama3.2 3B) failed in ways a scripted model never
does. A fake OpenAI-compatible server on 127.0.0.1 replays those replies here:

- a reply whose whole text is a tool call (`{"name": ..., "parameters": {...}}`, bare or in a
  fenced block) runs as that call; a JSON answer of another shape stays the answer;
- a call to an action type by its name, as if it were a tool, is refused with the way to
  propose it (`propose_action`, its action type id and its parameters), and a model that reads
  the refusal and proposes properly gets its proposal;
- the system message lists each action type the agent may propose with its parameters;
- semantic_search is offered only where the project has an embedding model, for an agent and for
  a Logic block's `tools: true`.

Run:
  python oms/test_small_model_robustness.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'small_model.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["MODEL_ENDPOINT_SECRET_SMALL_FAKE"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app import model_recordings  # noqa: E402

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


def text(content):
    return {"id": "t", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}]}


def call(name, arguments):
    return {"id": "c", "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "native_1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}}]}


def tool_results(body):
    return [m["content"] for m in body["messages"] if m["role"] == "tool"]


def reply(body):
    user = next(m["content"] for m in body["messages"] if m["role"] == "user")
    results = tool_results(body)
    if user.startswith("Flag Bravo"):
        if not results:  # llama3.2's reply: the action type, written as text, with a guessed parameter
            return text('{"name": "flag_customer", "parameters": {"object_id": "cust-1"}}')
        if len(results) == 1:  # it reads the refusal and proposes as told
            return call("propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-1"}})
        return text("Proposed flagging Customer Bravo [cust-1].")
    if user.startswith("Count fenced"):
        if not results:
            return text('```json\n{"name": "aggregate", "arguments": {"object_type_id": "customer"}}\n```')
        return text("There are 3 customers.")
    if user.startswith("Describe Alpha"):
        return text('{"name": "Customer Alpha", "tier": "gold"}')
    return text("(no script)")


class Fake:
    requests = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        Fake.requests.append(body)
        data = json.dumps(reply(body)).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}/v1"

# --- the parser alone ------------------------------------------------------------------------
parsed = model_recordings.text_tool_call('{"name": "get_object", "arguments": {"object_id": "x"}}', 2)
check(parsed == {"id": "text_2", "type": "function",
                 "function": {"name": "get_object", "arguments": json.dumps({"object_id": "x"})}}, "a bare call parses", parsed)
for answer in ('{"name": "Customer Alpha", "tier": "gold"}', 'The call would be {"name": "x", "parameters": {}}.',
               '{"name": "two words", "parameters": {}}', '{"name": "x", "parameters": "not an object"}',
               '{"parameters": {}}', "[1, 2]", "", None):
    check(model_recordings.text_tool_call(answer, 0) is None, "an answer stays an answer", answer)

# --- fixture ----------------------------------------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "sm-org", "display_name": "Small model"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "small", "organization_id": "sm-org", "display_name": "Small"}), "project", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "small",
                                      "properties": {"name": {"type": "string"}, "tier": {"type": "string"}}}), "type")
for index, name in enumerate(["Alpha", "Bravo", "Charlie"]):
    ok(client.post("/objects", json={"id": f"cust-{index}", "project_id": "small", "object_type_id": "customer",
                                     "properties": {"name": f"Customer {name}", "tier": "gold"}}), f"customer {index}")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer for review", "project_id": "small",
    "parameters": {"customer_id": {"type": "string", "required": True}, "note": {"type": "string"}},
    "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"tier": "flagged"}}]},
}), "action type")
ok(client.post("/models/gateway/providers", json={
    "id": "fake", "project_id": "small", "display_name": "Fake small model", "provider_type": "openai_compatible",
    "base_url": BASE, "secret_ref": "MODEL_ENDPOINT_SECRET_SMALL_FAKE",
    "configuration": {"external_calls_enabled": True, "default_model": "small-model"}}), "provider", 201)
ok(client.post("/agents", json={"id": "analyst", "display_name": "Analyst", "project_id": "small",
                                "allowed_object_types": ["customer"], "allowed_actions": ["flag_customer"]}), "agent")
ok(client.put("/aip/agents/analyst/tools", json={"tools": [], "model_provider_id": "fake"}), "agent tools")


def invoke(prompt):
    Fake.requests = []
    return ok(client.post("/aip/agents/analyst/invoke", json={"prompt": prompt}), f"invoke {prompt!r}")


# --- 1. an action type called by name, as text: refused with the way, then proposed --------------
out = invoke("Flag Bravo for review")
first = Fake.requests[0]
system = first["messages"][0]["content"]
check("flag_customer (Flag customer for review; parameters: customer_id string, required; note string)" in system,
      "the system message lists the action type with its parameters", system[-600:])
offered = sorted(tool["function"]["name"] for tool in first["tools"])
check("semantic_search" not in offered and "propose_action" in offered,
      "no embedding model: semantic_search is not offered", offered)
refusal = json.loads(tool_results(Fake.requests[1])[0])
check(refusal["status"] == 404 and "is an action type, not a tool" in refusal["error"]
      and refusal["propose_action"] == {"action_type_id": "flag_customer",
                                        "parameters": {"customer_id": "string, required", "note": "string"}}
      and "propose_action" in refusal["tools"], "the refusal says how to propose the action", refusal)
names = [c["tool"] for c in out["tool_calls"]]
check(names == ["flag_customer", "propose_action"], "the text call ran, then the proper proposal", out["tool_calls"])
check(out["tool_calls"][0]["policy_decision"] in ("ERROR", "DENIED") and out["proposed_actions"][0]["parameters"] == {"customer_id": "cust-1"}
      and out["proposed_actions"][0]["approval_request_id"], "the proposal opened its approval request", out["proposed_actions"])
check(out["answer"] == "Proposed flagging Customer Bravo [cust-1].", "the final answer is the model's text", out["answer"])

# --- 2. a call in a fenced block runs; a JSON answer of another shape is the answer ---------------
out = invoke("Count fenced customers")
check([c["tool"] for c in out["tool_calls"]] == ["aggregate"] and out["answer"] == "There are 3 customers.",
      "a fenced call runs", out)
out = invoke("Describe Alpha")
check(out["tool_calls"] == [] and out["answer"] == '{"name": "Customer Alpha", "tier": "gold"}' and len(Fake.requests) == 1,
      "a JSON answer that is not a call is the answer, asked once", out)

# --- 3. an unknown tool that is no action type: the plain refusal, with the tools offered ----------
from app import ontology_tools  # noqa: E402
from app.database import SessionLocal  # noqa: E402

with SessionLocal() as db:
    ctx = ontology_tools.ToolContext(db=db, principal=None, mask=None, projects={"small"}, action_types={"flag_customer"},
                                     allowed_tools={"search_objects", "get_object"}, origin="test")
    plain = ontology_tools.execute(ctx, "delete_everything", {})
    proposing_off = ontology_tools.execute(ctx, "flag_customer", {})
check(plain["is_error"] and plain["result"] == {"error": "unknown tool 'delete_everything'", "status": 404,
                                                "tools": ["get_object", "search_objects"]}, "an unknown tool lists the tools", plain)
check("propose_action" not in proposing_off["result"], "no way to propose is suggested when propose_action is not offered",
      proposing_off)

# --- 4. with an embedding model, semantic_search is offered ---------------------------------------
ok(client.post("/models/gateway/providers", json={
    "id": "hashed", "project_id": "small", "display_name": "Hashed embeddings", "provider_type": "deterministic",
    "configuration": {"embedding_model": "hashed-bag"}}), "embedding provider", 201)
invoke("Describe Alpha")
check("semantic_search" in {tool["function"]["name"] for tool in Fake.requests[0]["tools"]},
      "an embedding model: semantic_search is offered")

print(f"Small-model robustness verified: {passed} checks passed.")
