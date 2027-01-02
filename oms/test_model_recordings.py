"""Record, replay and scripted model providers, and prompted tool calling (N1 of PLAN_EVALS_ROUND_2026-12-28).

- A scripted provider answers an agent's tool loop from rules written here (`scripted_model`):
  the tool runs as the caller, the answer and citations come back, and no rule matching is a
  502 that says which round it was.
- A provider with `record` saves each exchange with a model server on 127.0.0.1; a replay
  provider then answers the same agent with the identical answer and tool calls while the
  server is shut down. A request that was not recorded is a 502 naming the missing hash.
  Embeddings record and replay the same way.
- Prompted tool calling sends no `tools`, describes them in the system message, and reads a
  JSON reply (plain or fenced) back into a tool call or an answer; anything else is the answer.
- Recordings and providers stay in their project: another project's token reads neither, a
  replay provider cannot name another project's provider, and a recording set in alpha does not
  answer a replay in beta. Bodies are withheld from a caller without `view_sensitive`; deleting
  a set needs `edit`.
- Recordings read back by a cleared caller are imported into a replay provider (as CI loads a
  file made on a developer's machine), their hashes computed again, and replay the run.

Run:
  python oms/test_model_recordings.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'model_recordings.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["RECORDING_LLM_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import model_gateway, model_recordings  # noqa: E402
from scripted_model import call, say, scripted_provider  # noqa: E402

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


# --- a model server to record against ---------------------------------------------------------
class Server:
    requests = []
    script = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        Server.requests.append({"path": self.path, "body": body})
        if self.path.endswith("/embeddings"):
            reply = {"data": [{"index": i, "embedding": [float(len(text)), 1.0, float(i)]}
                              for i, text in enumerate(body.get("input") or [])], "usage": {"prompt_tokens": 3}}
        else:
            reply = Server.script.pop(0) if Server.script else {"choices": [{"message": {"content": "(no script)"}}]}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def tool_reply(call_id, name, arguments):
    return {"id": f"cmpl-{call_id}", "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4}}


def text_reply(text):
    return {"id": "cmpl-final", "choices": [{"index": 0, "finish_reason": "stop",
                                             "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 21, "completion_tokens": 6}}


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
SERVER_URL = f"http://127.0.0.1:{server.server_address[1]}/v1"


# --- 0. prompted replies, parsed on their own -------------------------------------------------
def parsed(text):
    response = model_recordings.prompted_response({"choices": [{"message": {"role": "assistant", "content": text}}]}, 3)
    return response["choices"][0]["message"]


message = parsed('{"tool": "get_object", "arguments": {"object_id": "cust-1"}}')
check(message["content"] is None and message["tool_calls"][0]["function"]["name"] == "get_object"
      and json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"object_id": "cust-1"}
      and message["tool_calls"][0]["id"] == "prompted_3", "a prompted tool call becomes a native one", message)
message = parsed('Sure.\n```json\n{"tool": "search_objects", "arguments": {"object_type_id": "customer"}}\n```')
check(message["tool_calls"][0]["function"]["name"] == "search_objects",
      "prose around the JSON is tolerated: the text from the first { to the last } is read", message)
message = parsed('```json\n{"tool": "search_objects", "arguments": {"object_type_id": "customer"}}\n```')
check(message["tool_calls"][0]["function"]["name"] == "search_objects", "a fenced JSON tool call is read", message)
message = parsed('```\n{"answer": "Two gold customers."}\n```')
check(message == {"role": "assistant", "content": "Two gold customers."}, "a fenced answer is unwrapped", message)
message = parsed('{"answer": "Done [cust-0]."}')
check(message["content"] == "Done [cust-0]." and not message.get("tool_calls"), "a JSON answer is the answer", message)
message = parsed("I think the answer is 42, but {this is not json")
check(message["content"] == "I think the answer is 42, but {this is not json" and not message.get("tool_calls"),
      "an unparseable reply is the final answer, as written", message)
message = parsed('{"tool": "get_object", "arguments": "cust-1"}')
check(message["tool_calls"][0]["function"]["arguments"] == "cust-1",
      "arguments that are not an object go through as they are (the loop refuses them)", message)
message = parsed('{"tool": "search_objects", "arguments": {"object_type_id": "holdings", "filters": {"eq": {"ticker": "SPY"}}}')
check(message["tool_calls"][0]["function"]["name"] == "search_objects"
      and json.loads(message["tool_calls"][0]["function"]["arguments"])["filters"] == {"eq": {"ticker": "SPY"}},
      "a call one closing brace short is read as the call (qwen2.5 1.5B, file-data eval)", message)
message = parsed('{"tool": "get_object", "arguments": {"object_id": "a}b"')
check(message["tool_calls"][0]["function"]["arguments"] == '{"object_id": "a}b"}',
      "braces inside strings are not counted", message)
for broken in ('{"tool": "get_object", "arguments": {"object_id": "x', '{"tool": "a", "arguments": {"ids": [1, 2}',
               '{"tool": "a", "arguments": {{{{"x": 1'):
    message = parsed(broken)
    check(message["content"] == broken and not message.get("tool_calls"),
          "an open string, an open list or more than three missing braces stays the answer", message)
check(model_recordings.parse_prompted(None) is None and model_recordings.parse_prompted("[1, 2]") is None,
      "no text, or JSON that is not an object, parses to nothing")
sent = model_recordings.prompted_payload({
    "model": "m", "tool_choice": "auto",
    "tools": [{"type": "function", "function": {"name": "get_object", "description": "Read one object.",
                                                 "parameters": {"type": "object"}}}],
    "messages": [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "q"},
                 {"role": "assistant", "content": None, "tool_calls": [
                     {"id": "x1", "type": "function", "function": {"name": "get_object", "arguments": '{"object_id": "a"}'}}]},
                 {"role": "tool", "tool_call_id": "x1", "content": '{"id": "a"}'}]})
check("tools" not in sent and "tool_choice" not in sent, "a prompted request sends no tools", sent)
check(sent["messages"][0]["role"] == "system" and sent["messages"][0]["content"].startswith("Be brief.")
      and "get_object: Read one object." in sent["messages"][0]["content"]
      and model_recordings.PROMPTED_FORMAT in sent["messages"][0]["content"],
      "the tools and the reply format end the system message", sent["messages"][0])
check(sent["messages"][2] == {"role": "assistant", "content": '{"arguments": {"object_id": "a"}, "tool": "get_object"}'}
      and sent["messages"][3] == {"role": "user", "content": 'Result of get_object:\n{"id": "a"}'},
      "an earlier call and its result are written as JSON and a user message", sent["messages"][2:])
first = model_recordings.request_hash("chat", {"model": "m", "messages": [{"role": "user", "content": "q"}], "temperature": 0})
check(first == model_recordings.request_hash("chat", {"messages": [{"content": "q", "role": "user"}], "model": "m", "seed": 7}),
      "the hash ignores key order and sampling parameters")
check(first != model_recordings.request_hash("chat", {"model": "m2", "messages": [{"role": "user", "content": "q"}]}),
      "the hash covers the model")
vector = model_recordings.scripted_vector("hello")
check(vector == model_recordings.scripted_vector("hello") and vector != model_recordings.scripted_vector("hello!")
      and len(vector) == 64 and abs(sum(v * v for v in vector) - 1) < 1e-6, "scripted vectors are fixed unit hashes")


# --- fixture, as the local administrator ---------------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "rec-org", "display_name": "Recordings"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "rec-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "customer type")
for i in range(4):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver", "salary": 500000 + i}}), f"customer {i}")
ok(client.post("/object-types", json={"id": "beta_thing", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")

for bad, reason in (
    ({"provider_type": "scripted", "configuration": {"script": [{"reply": {"content": "a", "tool_calls": []}}]}}, "both replies"),
    ({"provider_type": "scripted", "configuration": {"script": [{"match": {"turn": 1}, "reply": {"content": "a"}}]}}, "unknown match"),
    ({"provider_type": "scripted", "configuration": {"script": [{"reply": {"tool_calls": [{"name": "x", "arguments": "y"}]}}]}},
     "arguments not an object"),
    ({"provider_type": "scripted", "configuration": {"tool_calling": "sometimes"}}, "unknown tool calling"),
    ({"provider_type": "replay", "configuration": {}}, "replay without a set"),
    ({"provider_type": "deterministic", "configuration": {"record": True}}, "record on a provider that calls nothing"),
):
    ok(client.post("/models/gateway/providers", json={"project_id": "alpha", "display_name": "bad", **bad}),
       f"a provider with {reason} is refused", 422)

READ_CUSTOMERS = {"object_type_id": "customer", "filters": {"tier": "gold"}}
scripted_provider(client, "alpha", [
    call("search_objects", READ_CUSTOMERS, round=0),
    say("Gold customers: [cust-0] [cust-2].", last_tool_name="search_objects"),
], provider_id="script")
scripted_provider(client, "alpha", [
    call("search_objects", READ_CUSTOMERS, round=0),
    say("Prompted: [cust-0] [cust-2].", round=1),
], provider_id="script_prompted", tool_calling="prompted")
scripted_provider(client, "alpha", [call("search_objects", READ_CUSTOMERS, round=0)], provider_id="script_short")
scripted_provider(client, "beta", [say("beta")], provider_id="beta_script")
ok(client.post("/models/gateway/providers", json={
    "id": "recorder", "project_id": "alpha", "display_name": "Recorder", "provider_type": "openai_compatible",
    "base_url": SERVER_URL, "secret_ref": "RECORDING_LLM_KEY",
    "configuration": {"external_calls_enabled": True, "default_model": "small-model", "record": True,
                      "recording_set": "run1", "embedding_model": "small-embed"}}), "recording provider", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "prompted_rec", "project_id": "alpha", "display_name": "Prompted recorder", "provider_type": "local_http",
    "base_url": SERVER_URL, "secret_ref": "RECORDING_LLM_KEY",
    "configuration": {"external_calls_enabled": True, "default_model": "tiny-model", "record": True,
                      "recording_set": "prompted1", "tool_calling": "prompted"}}), "prompted recording provider", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "replayer", "project_id": "alpha", "display_name": "Replayer", "provider_type": "replay",
    "configuration": {"recording_set": "run1", "source_provider_id": "recorder", "default_model": "small-model",
                      "embedding_model": "small-embed"}}), "replay provider", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "replayer_prompted", "project_id": "alpha", "display_name": "Prompted replayer", "provider_type": "replay",
    "configuration": {"recording_set": "prompted1", "source_provider_id": "prompted_rec", "default_model": "tiny-model"}}),
   "prompted replay provider (tool calling taken from its source)", 201)
ok(client.post("/models/gateway/providers", json={
    "project_id": "beta", "display_name": "Cross", "provider_type": "replay",
    "configuration": {"recording_set": "run1", "source_provider_id": "recorder"}}),
   "a replay provider cannot name another project's provider", 422)
ok(client.post("/models/gateway/providers", json={
    "id": "beta_replayer", "project_id": "beta", "display_name": "Beta replayer", "provider_type": "replay",
    "configuration": {"recording_set": "run1", "default_model": "small-model"}}), "beta replay provider", 201)
catalog = ok(client.get("/models/gateway/catalog"), "catalog")
check({"scripted", "replay"} <= set(catalog["provider_types"]) and catalog["tool_calling"] == ["native", "prompted"],
      "the catalog lists the new types and modes", catalog)

ok(client.post("/logic-functions", json={"id": "ask_script", "display_name": "Ask", "project_id": "alpha", "blocks": [
    {"type": "llm", "provider_id": "script_logic", "prompt": "$prompt", "tools": True, "output": "llm"}]}), "logic ask")
scripted_provider(client, "alpha", [
    say("There are 4 customers.", last_tool_name="aggregate"),  # first: the user's words stay the last user message
    call("aggregate", {"object_type_id": "customer", "op": "count"}, last_user_contains="How many"),
    say("I only count customers."),
], provider_id="script_logic")
for agent_id in ("scripted", "prompted", "recorded", "prompted_recorded", "missing"):
    ok(client.post("/agents", json={"id": agent_id, "display_name": agent_id.title(), "project_id": "alpha",
                                    "allowed_object_types": ["customer"], "allowed_actions": []}), f"agent {agent_id}")
for agent_id, provider_id in (("scripted", "script"), ("prompted", "script_prompted"), ("recorded", "recorder"),
                              ("prompted_recorded", "prompted_rec"), ("missing", "script_short")):
    ok(client.put(f"/aip/agents/{agent_id}/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                          "model_provider_id": provider_id}), f"{agent_id} tools")
ok(client.put("/aip/agents/scripted/tools", json={"tools": [], "model_provider_id": "beta_script"}),
   "another project's scripted provider reads as missing", 404)

# --- callers: an alpha token without view_sensitive, a view-only alpha token, a beta token -----
ok(client.post("/admin/service-accounts", json={"id": "rec-bot", "display_name": "Bot", "organization_id": "rec-org"}),
   "service account", 201)


def token(*scopes):
    return {"Authorization": "Bearer " + ok(client.post("/admin/tokens", json={
        "principal_type": "service_account", "principal_id": "rec-bot", "scopes": list(scopes)}), "token", 201)["token"]}


H = token("project:alpha:view", "project:alpha:edit", "project:alpha:execute")
VIEWER = token("project:alpha:view")
BETA = token("project:beta:view", "project:beta:edit", "project:beta:execute")
os.environ["AUTH_MODE"] = "oidc"

try:
    # --- 1. a scripted model runs an agent's tool loop -------------------------------------------
    run = ok(client.post("/aip/agents/scripted/invoke", json={"prompt": "Which customers are gold?"}, headers=H), "scripted")
    check(run["answer"] == "Gold customers: [cust-0] [cust-2].", "the scripted answer comes back", run["answer"])
    check([c["tool"] for c in run["tool_calls"]] == ["search_objects"] and run["tool_calls"][0]["input"] == READ_CUSTOMERS,
          "the scripted tool call ran", run["tool_calls"])
    rows = run["tool_calls"][0]["output"]["rows"]
    check({row["id"] for row in rows} == {"cust-0", "cust-2"} and all(row["properties"]["salary"] == "***" for row in rows),
          "as the caller, masked", rows)
    check({("ontology_object", "cust-0"), ("ontology_object", "cust-2")} <= {(c["type"], c["id"]) for c in run["citations"]},
          "with citations", run["citations"])
    check(run["llm"]["used"] and run["llm"]["provider_id"] == "script" and run["llm"]["rounds"] == 2,
          "the run says the scripted model answered in two rounds", run["llm"])
    runs = ok(client.get("/models/gateway/runs", params={"provider_id": "script"}, headers=H), "scripted runs")["runs"]
    check(runs and runs[0]["status"] == "SUCCEEDED" and runs[0]["policy_decision"]["external_call"] is False,
          "the gateway records the run, as no external call", runs[:1])

    prompted = ok(client.post("/aip/agents/prompted/invoke", json={"prompt": "Gold?"}, headers=H), "prompted scripted")
    check(prompted["answer"] == "Prompted: [cust-0] [cust-2]." and prompted["tool_calls"][0]["tool"] == "search_objects"
          and prompted["tool_calls"][0]["tool_call_id"] == "prompted_0",
          "a scripted model in prompted mode replies in JSON text, read back as a tool call", prompted)

    logic = ok(client.post("/logic-functions/ask_script/run", json={"inputs": {"prompt": "How many customers?"}}, headers=H),
               "logic block on a scripted model")
    llm = logic["outputs"]["llm"]
    check(llm["mode"] == "provider" and llm["response"] == "There are 4 customers."
          and llm["tool_calls"][0]["name"] == "aggregate" and not llm["tool_calls"][0]["is_error"],
          "a Logic block's tool loop runs on a scripted model, matched by the user's words", llm)
    other = ok(client.post("/logic-functions/ask_script/run", json={"inputs": {"prompt": "Hello"}}, headers=H), "logic other")
    check(other["outputs"]["llm"]["response"] == "I only count customers." and other["outputs"]["llm"]["tool_calls"] == [],
          "a rule with no match condition answers what the others do not", other["outputs"]["llm"])
    inferred = ok(client.post("/models/gateway/infer", json={"project_id": "alpha", "provider_id": "script_logic",
                                                             "model_name": "scripted-model",
                                                             "messages": [{"role": "user", "content": "Hi"}]}, headers=H),
                  "plain inference on a scripted provider")
    check(inferred["output"]["content"] == "I only count customers.", "the inference route answers from the script", inferred)

    failed = ok(client.post("/aip/agents/missing/invoke", json={"prompt": "list"}, headers=H), "scripted miss", 502)
    check("No scripted rule matches round 1" in json.dumps(failed) and "search_objects" in json.dumps(failed),
          "a request no rule matches fails with a gateway error that says which round and tool", failed)

    # --- 2. record against a model server, then replay without it --------------------------------
    Server.requests = []
    Server.script = [tool_reply("call_a", "search_objects", READ_CUSTOMERS),
                     tool_reply("call_b", "get_object", {"object_id": "cust-2"}),
                     text_reply("Recorded: [cust-0] [cust-2]; cust-2 is gold.")]
    recorded = ok(client.post("/aip/agents/recorded/invoke", json={"prompt": "Tell me about gold customers"}, headers=H),
                  "recorded run")
    check(len(Server.requests) == 3 and recorded["answer"] == "Recorded: [cust-0] [cust-2]; cust-2 is gold.",
          "the recording run asked the server three times", Server.requests)
    listing = ok(client.get("/models/gateway/providers/recorder/recordings", headers=H), "recordings, uncleared")
    check(len(listing["recordings"]) == 3 and listing["bodies_withheld"]
          and all("request" not in item and "response" not in item for item in listing["recordings"])
          and {item["recording_set"] for item in listing["recordings"]} == {"run1"},
          "three recordings, listed without bodies for a caller without view_sensitive", listing)
    os.environ["AUTH_MODE"] = "local"
    full = ok(client.get("/models/gateway/providers/recorder/recordings"), "recordings, cleared")
    os.environ["AUTH_MODE"] = "oidc"
    by_hash = {item["request_hash"]: item for item in full["recordings"]}
    check(not full["bodies_withheld"] and set(by_hash) == {item["request_hash"] for item in listing["recordings"]},
          "a cleared caller sees the bodies", full["bodies_withheld"])
    sent_bodies = [request["body"] for request in Server.requests]
    check(sorted(json.dumps(item["request"], sort_keys=True) for item in full["recordings"])
          == sorted(json.dumps(body, sort_keys=True) for body in sent_bodies),
          "each recording holds the request exactly as sent")
    check("500000" not in json.dumps(full) and "500002" not in json.dumps(full) and '\\"***\\"' in json.dumps(full),
          "recorded tool results are masked as they were sent")
    check("fake-key-for-tests" not in json.dumps(full), "no recording holds the token")
    check(all(model_recordings.request_hash("chat", body) in by_hash for body in sent_bodies),
          "each recording is found by the hash of what was sent")

    server_requests = len(Server.requests)
    ok(client.put("/aip/agents/recorded/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                      "model_provider_id": "replayer"}, headers=H), "recorded now replays")
    server.shutdown()
    server.server_close()
    replay = ok(client.post("/aip/agents/recorded/invoke", json={"prompt": "Tell me about gold customers"}, headers=H),
                "replayed run, with the server shut down")
    check(len(Server.requests) == server_requests, "the replay made no request", len(Server.requests))
    check(replay["answer"] == recorded["answer"], "the replay gives the identical answer", replay["answer"])
    strip = lambda calls: [(c["tool"], c["tool_call_id"], c["input"], c["output"]) for c in calls]  # noqa: E731
    check(strip(replay["tool_calls"]) == strip(recorded["tool_calls"]), "and the identical tool calls and results",
          [strip(replay["tool_calls"]), strip(recorded["tool_calls"])])
    check(replay["citations"] == recorded["citations"] and replay["llm"]["provider_id"] == "replayer",
          "and citations, from the replay provider", replay["llm"])
    missed = ok(client.post("/aip/agents/recorded/invoke", json={"prompt": "Something never recorded"}, headers=H),
                "a replay miss", 502)
    text = json.dumps(missed)
    check("No chat recording in set 'run1' for request hash" in text, "a miss is a gateway error naming the set", missed)
    db = SessionLocal()
    # The retrieved context follows the question (the rows whose values hold its words come first,
    # PLAN_FILE_SOURCES_2027-01-02), so the missing request differs from the recorded one in its
    # system message too: the hash it names is one no recording holds.
    import re as re_module
    named = re_module.search(r"request hash ([0-9a-f]{64})", text)
    check(named is not None and named.group(1) not in by_hash, "and the hash that was missing", missed)

    # Embeddings record and replay the same way (the server is gone, so the recording is made first
    # against a second server).
    server2 = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server2.serve_forever, daemon=True).start()
    recorder = db.get(model_gateway.ModelGatewayProvider, "recorder")
    recorder.base_url = f"http://127.0.0.1:{server2.server_address[1]}/v1"
    db.commit()
    pending = []
    vectors = model_gateway.embed(recorder, "small-embed", ["alpha", "beta gamma"], db=db, pending=pending)
    model_gateway.write_recordings(db, recorder, pending)
    db.commit()
    server2.shutdown()
    server2.server_close()
    check(vectors == [[5.0, 1.0, 0.0], [10.0, 1.0, 1.0]] and len(pending) == 1, "an embedding is recorded", vectors)
    replayer = db.get(model_gateway.ModelGatewayProvider, "replayer")
    check(model_gateway.embed(replayer, "small-embed", ["alpha", "beta gamma"], db=db) == vectors,
          "and replayed with the same vectors and no server")
    try:
        model_gateway.embed(replayer, "small-embed", ["unrecorded"], db=db)
        check(False, "an unrecorded embedding must miss")
    except model_gateway.EmbeddingUnavailable as exc:
        check("No embedding recording in set 'run1' for request hash" in str(exc), "an embedding miss names the hash", str(exc))
    scripted = db.get(model_gateway.ModelGatewayProvider, "script")
    check(model_gateway.embed(scripted, "any", ["hello"]) == [model_recordings.scripted_vector("hello")],
          "a scripted provider embeds with hash vectors")
    db.close()

    # --- 3. prompted tool calling against a model server, recorded and replayed ------------------
    server3 = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server3.serve_forever, daemon=True).start()
    db = SessionLocal()
    db.get(model_gateway.ModelGatewayProvider, "prompted_rec").base_url = f"http://127.0.0.1:{server3.server_address[1]}/v1"
    db.commit()
    db.close()
    Server.requests = []
    Server.script = [text_reply('```json\n{"tool": "search_objects", "arguments": {"object_type_id": "customer", '
                                '"filters": {"tier": "gold"}}}\n```'),
                     text_reply("cust-0 and cust-2, I believe (not JSON at all)")]
    small = ok(client.post("/aip/agents/prompted_recorded/invoke", json={"prompt": "Gold ones?"}, headers=H), "prompted run")
    server3.shutdown()
    server3.server_close()
    first, second = (request["body"] for request in Server.requests)
    check("tools" not in first and "tool_choice" not in first, "a prompted provider is sent no tools", sorted(first))
    check(model_recordings.PROMPTED_FORMAT in first["messages"][0]["content"]
          and "search_objects:" in first["messages"][0]["content"], "the system message describes the tools and format")
    check(second["messages"][-2]["role"] == "assistant" and json.loads(second["messages"][-2]["content"])["tool"] == "search_objects"
          and second["messages"][-1]["role"] == "user" and second["messages"][-1]["content"].startswith("Result of search_objects:"),
          "the call and its result go back as text", second["messages"][-2:])
    check(small["tool_calls"][0]["input"] == READ_CUSTOMERS and small["tool_calls"][0]["output"]["count"] == 2,
          "the fenced JSON reply ran the tool", small["tool_calls"])
    check(small["answer"] == "cust-0 and cust-2, I believe (not JSON at all)", "a reply that is not JSON is the answer",
          small["answer"])
    ok(client.put("/aip/agents/prompted_recorded/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                               "model_provider_id": "replayer_prompted"}, headers=H),
       "prompted replays")
    again = ok(client.post("/aip/agents/prompted_recorded/invoke", json={"prompt": "Gold ones?"}, headers=H), "prompted replay")
    check(again["answer"] == small["answer"] and strip(again["tool_calls"]) == strip(small["tool_calls"]),
          "a prompted run replays identically, the replay taking its source's tool calling", again)

    # --- 4. recordings and providers stay in their project -----------------------------------------
    ok(client.get("/models/gateway/providers/recorder/recordings", headers=BETA), "beta cannot list alpha's recordings", 403)
    beta_list = ok(client.get("/models/gateway/providers", params={"project_id": "beta"}, headers=BETA), "beta providers")
    check({p["id"] for p in beta_list["providers"]} == {"beta_script", "beta_replayer"}, "beta lists only its own providers",
          beta_list)
    ok(client.delete("/models/gateway/providers/recorder/recordings", params={"recording_set": "run1"}, headers=BETA),
       "beta cannot delete alpha's recordings", 403)
    beta_replays = ok(client.get("/models/gateway/providers/beta_replayer/recordings", headers=BETA), "beta's set")
    check(beta_replays["recordings"] == [], "a set of the same name in alpha is not beta's", beta_replays)
    ok(client.post("/agents", json={"id": "beta_agent", "display_name": "Beta", "project_id": "beta",
                                    "allowed_object_types": ["beta_thing"], "allowed_actions": []}, headers=BETA), "beta agent")
    ok(client.put("/aip/agents/beta_agent/tools", json={"tools": [], "model_provider_id": "beta_replayer"}, headers=BETA),
       "beta agent replays")
    beta_miss = ok(client.post("/aip/agents/beta_agent/invoke", json={"prompt": "Tell me about gold customers"},
                               headers=BETA), "beta replay", 502)
    check("No chat recording in set 'run1'" in json.dumps(beta_miss), "alpha's recordings never answer beta", beta_miss)
    ok(client.put("/aip/agents/beta_agent/tools", json={"tools": [], "model_provider_id": "replayer"}, headers=BETA),
       "beta's agent cannot use alpha's replay provider", 404)

    # --- 5. listing needs view; deleting a set needs edit ---------------------------------------------
    viewed = ok(client.get("/models/gateway/providers/replayer/recordings", headers=VIEWER), "a viewer lists the set")
    check(len(viewed["recordings"]) == 4 and viewed["bodies_withheld"],
          "a replay provider lists the set it answers from (three chats and an embedding), without bodies", viewed)
    ok(client.delete("/models/gateway/providers/recorder/recordings", params={"recording_set": "run1"}, headers=VIEWER),
       "a viewer cannot delete a set", 403)
    deleted = ok(client.delete("/models/gateway/providers/recorder/recordings", params={"recording_set": "run1"}, headers=H),
                 "edit deletes the set")
    check(deleted["deleted"] == 4, "the whole set is deleted", deleted)
    check(ok(client.get("/models/gateway/providers/recorder/recordings", headers=H), "after")["recordings"] == [],
          "and it is gone")
    check(ok(client.get("/models/gateway/providers/prompted_rec/recordings", headers=H), "other set")["recordings"],
          "another set is kept")
    ok(client.post("/aip/agents/recorded/invoke", json={"prompt": "Tell me about gold customers"}, headers=H),
       "with the set deleted, the replay misses", 502)

    # --- 6. recordings made elsewhere are imported, as CI does ----------------------------------------
    os.environ["AUTH_MODE"] = "local"
    ok(client.post("/models/gateway/providers", json={
        "id": "ci_replayer", "project_id": "alpha", "display_name": "CI replayer", "provider_type": "replay",
        "configuration": {"recording_set": "ci", "default_model": "small-model"}}), "CI replay provider", 201)
    os.environ["AUTH_MODE"] = "oidc"
    exported = [{"kind": item["kind"], "request": item["request"], "response": item["response"], "request_hash": "forged"}
                for item in full["recordings"]]
    ok(client.post("/models/gateway/providers/ci_replayer/recordings", json={"recording_set": "ci", "recordings": exported},
                   headers=VIEWER), "a viewer cannot import", 403)
    ok(client.post("/models/gateway/providers/ci_replayer/recordings", json={"recording_set": "other", "recordings": exported},
                   headers=H), "a replay provider imports only into its own set", 422)
    imported = ok(client.post("/models/gateway/providers/ci_replayer/recordings",
                              json={"recording_set": "ci", "recordings": exported}, headers=H), "import", 201)
    check(imported["imported"] == 3, "three recordings imported", imported)
    ok(client.post("/models/gateway/providers/ci_replayer/recordings",
                   json={"recording_set": "ci", "recordings": exported}, headers=H), "import again", 201)
    listed = ok(client.get("/models/gateway/providers/ci_replayer/recordings", headers=H), "imported list")["recordings"]
    check(len(listed) == 3 and {item["request_hash"] for item in listed} == set(by_hash),
          "the hashes are computed from the requests, not taken from the file, and importing twice replaces", listed)
    ok(client.put("/aip/agents/recorded/tools", json={"tools": [], "retrieval": {"ontology": ["customer"]},
                                                      "model_provider_id": "ci_replayer"}, headers=H), "recorded uses CI replay")
    ci = ok(client.post("/aip/agents/recorded/invoke", json={"prompt": "Tell me about gold customers"}, headers=H),
            "replay from imported recordings")
    check(ci["answer"] == recorded["answer"] and strip(ci["tool_calls"]) == strip(recorded["tool_calls"]),
          "imported recordings replay the run identically", ci)
    gone = ok(client.delete("/models/gateway/providers/ci_replayer/recordings", params={"recording_set": "ci"}, headers=H),
              "delete imported")
    check(gone["deleted"] == 3, "a replay provider deletes what was imported into it", gone)
finally:
    os.environ["AUTH_MODE"] = "local"

print(f"Model recordings verified: {passed} checks passed.")
