"""What the first real-model eval taught the agent path (E1 of PLAN_EVALS_ROUND_2026-12-28).

Small open models on Ollama (qwen2.5 1.5B, llama3.2 3B) failed in ways a scripted model never
does. A fake OpenAI-compatible server on 127.0.0.1 replays those replies here:

- a reply whose whole text, or whose last object after a sentence, is a tool call (`{"name": ..., "parameters": {...}}`, bare or in a
  fenced block) runs as that call; a JSON answer of another shape stays the answer;
- a call to an action type by its name, as if it were a tool, is read as `propose_action` of
  that action type (recorded as propose_action, with `called_as`); wrong parameters are refused
  by propose_action's own checks, with the parameters the action takes;
- filters in the shapes small models write (a JSON string, operator first) are read as the
  documented shape, and checked against the mask after that, so a masked property is refused
  however it is written; a limit written as text is read as a number;
- search_objects sorts with `order_by` ("-revenue": highest first), never by a masked property;
- get_object's refusal says how to find an object by a property, the same for a missing object
  as for one the caller may not see;
- each action type the agent may propose is offered as a tool of its own, and the system message
  lists it with its parameters;
- semantic_search is offered only where the project has an embedding model, for an agent and for
  a Logic block's `tools: true`.

What the file-data eval taught it (PLAN_FILE_SOURCES_2027-01-01, round 5):

- a filter of null that finds nothing says what null asks for;
- get_object takes the id as `id` or as a list of one under `object_ids`, and a key without its
  type when the type is given;
- search_around with an object type and neither a link type nor start objects is a search of
  that type (recorded with `read_as`); a link type that is not there says how to search;
- a refusal for a missing object_type_id says how to find one;
- filters written as Python, as JSON a brace short, or wrapped as `properties` are read;
- the system message names each object type's properties and the link types between them, or
  says there are none.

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

client = TestClient(app, base_url="http://localhost")  # /mcp answers only allowed hosts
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
    if user.startswith("Flag Charlie"):
        if not results:  # the action type called natively by its name, with the right parameter
            return call("flag_customer", {"object_type_id": "customer", "parameters": {"customer_id": "cust-2"}})
        return text("Proposed flagging Customer Charlie [cust-2].")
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
trailing = model_recordings.text_tool_call(
    'The filters were wrong. I\'ll try again.  {"name": "search_objects", "parameters": {"object_type_id": "holdings"}', 1)
check(trailing is not None and trailing["function"]["name"] == "search_objects"
      and json.loads(trailing["function"]["arguments"]) == {"object_type_id": "holdings"},
      "a call that ends a reply after a sentence, a brace short, runs (llama3.2 3B, file-data eval)", trailing)
for answer in ('I found it. {"name": "Fund Alpha", "shares": 3000}', 'See {"name": "x", "parameters": {}} above.'):
    check(model_recordings.text_tool_call(answer, 0) is None, "an object that is not a call, or does not end the reply, is text",
          answer)

# --- fixture ----------------------------------------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "sm-org", "display_name": "Small model"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "small", "organization_id": "sm-org", "display_name": "Small"}), "project", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "small", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "revenue": {"type": "number"},
    "salary": {"type": "number", "sensitive": True}}}), "type")
REVENUE = {"Alpha": 120, "Bravo": 45, "Charlie": 310}
for index, name in enumerate(["Alpha", "Bravo", "Charlie"]):
    ok(client.post("/objects", json={"id": f"cust-{index}", "project_id": "small", "object_type_id": "customer",
                                     "properties": {"name": f"Customer {name}", "tier": "gold" if index != 1 else "silver",
                                                    "revenue": REVENUE[name], "salary": 1000 + index}}), f"customer {index}")
ok(client.post("/objects", json={"id": "cust-x", "project_id": "small", "object_type_id": "customer",
                                 "properties": {"name": "Customer X", "tier": "silver"}}), "a customer with no revenue")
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


# --- 1. an action type called by name: read as propose_action ------------------------------------
out = invoke("Flag Bravo for review")
first = Fake.requests[0]
system = first["messages"][0]["content"]
check("Object types, with their properties: customer (name, revenue, salary, tier)" in system
      and "there are no link types between them, so search_around has nothing to follow" in system,
      "the system message names each type's properties and says there is no link type to follow", system)
check("flag_customer (Flag customer for review; parameters: customer_id string, required; note string)" in system,
      "the system message lists the action type with its parameters", system[-600:])
offered = sorted(tool["function"]["name"] for tool in first["tools"])
check("semantic_search" not in offered and "propose_action" in offered,
      "no embedding model: semantic_search is not offered", offered)
action_tool = next(tool["function"] for tool in first["tools"] if tool["function"]["name"] == "flag_customer")
check(action_tool["parameters"] == {"type": "object", "additionalProperties": False, "required": ["customer_id"],
                                    "properties": {"customer_id": {"type": "string"}, "note": {"type": "string"},
                                                   "reason": {"type": "string", "maxLength": 1000,
                                                              "description": "Why the action is proposed."}}}
      and "NOT applied" in action_tool["description"], "the action is offered as a tool of its own", action_tool)
refusal = json.loads(tool_results(Fake.requests[1])[0])
check(refusal["status"] == 422 and refusal["read_as"] == "propose_action" and refusal["called_as"] == "flag_customer"
      and refusal["validation_errors"] == ["Missing required parameter 'customer_id'"]
      and refusal["expected_parameters"] == {"customer_id": "string, required", "note": "string"},
      "a guessed parameter is refused by propose_action's checks, with the parameters it takes", refusal)
check([c["tool"] for c in out["tool_calls"]] == ["propose_action", "propose_action"]
      and out["tool_calls"][0]["called_as"] == "flag_customer" and "called_as" not in out["tool_calls"][1],
      "both calls are recorded as propose_action, the first with the name it was called by", out["tool_calls"])
check(len(out["proposed_actions"]) == 1 and out["proposed_actions"][0]["parameters"] == {"customer_id": "cust-1"}
      and out["proposed_actions"][0]["approval_request_id"], "the proper proposal opened its approval request", out["proposed_actions"])
check(out["answer"] == "Proposed flagging Customer Bravo [cust-1].", "the final answer is the model's text", out["answer"])
out = invoke("Flag Charlie for review")
check([c["tool"] for c in out["tool_calls"]] == ["propose_action"] and out["tool_calls"][0]["called_as"] == "flag_customer"
      and out["proposed_actions"][0]["parameters"] == {"customer_id": "cust-2"}
      and out["proposed_actions"][0]["approval_request_id"] and out["proposed_actions"][0]["policy_decision"] == "APPROVAL_REQUIRED",
      "a native call by the action's name, its parameters wrapped, opens the approval request", out)

# --- 2. a call in a fenced block runs; a JSON answer of another shape is the answer ---------------
out = invoke("Count fenced customers")
check([c["tool"] for c in out["tool_calls"]] == ["aggregate"] and out["answer"] == "There are 3 customers.",
      "a fenced call runs", out)
out = invoke("Describe Alpha")
check(out["tool_calls"] == [] and out["answer"] == '{"name": "Customer Alpha", "tier": "gold"}' and len(Fake.requests) == 1,
      "a JSON answer that is not a call is the answer, asked once", out)

# --- 3. an unknown tool: the refusal lists the tools; no action type is read without propose_action --
from app import ontology_tools  # noqa: E402
from app.database import SessionLocal  # noqa: E402

with SessionLocal() as db:
    ctx = ontology_tools.ToolContext(db=db, principal=None, mask=None, projects={"small"}, action_types={"flag_customer"},
                                     allowed_tools={"search_objects", "get_object"}, origin="test")
    plain = ontology_tools.execute(ctx, "delete_everything", {})
    proposing_off = ontology_tools.execute(ctx, "flag_customer", {"customer_id": "cust-1"})
check(plain["is_error"] and plain["result"] == {"error": "unknown tool 'delete_everything'", "status": 404,
                                                "tools": ["get_object", "search_objects"]}, "an unknown tool lists the tools", plain)
check(proposing_off["result"] == {"error": "unknown tool 'flag_customer'", "status": 404, "tools": ["get_object", "search_objects"]},
      "without propose_action, an action type's name is just an unknown tool", proposing_off)

# --- filters, order and lookups, through /mcp as a reader without view_sensitive ---------------------
ok(client.post("/admin/service-accounts", json={"id": "sm-bot", "display_name": "Small bot", "organization_id": "sm-org"}),
   "service account", 201)
READER = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "sm-bot",
                                               "scopes": ["project:small:view"]}), "reader token", 201)["token"]
OUTSIDER = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "sm-bot",
                                                 "scopes": ["project:elsewhere:view"]}), "outsider token", 201)["token"]
counter = {"id": 0}


def mcp(name, arguments, bearer=READER):
    counter["id"] += 1
    reply = ok(client.post("/mcp", json={"jsonrpc": "2.0", "id": counter["id"], "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}},
                           headers={"Authorization": f"Bearer {bearer}"}), f"tools/call {name}")
    return reply["result"]["isError"], reply["result"]["structuredContent"]


os.environ["AUTH_MODE"] = "oidc"
try:
    def gold(filters, label):
        error, content = mcp("search_objects", {"object_type_id": "customer", "filters": filters})
        check(not error and sorted(r["id"] for r in content["rows"]) == ["cust-0", "cust-2"], label, content)

    gold({"tier": "gold"}, "the documented shape")
    gold('{"tier": "gold"}', "a JSON string of the filters")
    gold({"eq": {"tier": "gold"}}, "operator first")
    gold({"eq": {"name": "tier", "value": "gold"}}, "operator first, the property named by a key")
    gold({"eq": {"tier": "gold"}, "name": {"contains": "customer"}}, "operator first beside the documented shape")
    gold({"op": "eq", "prop": "tier", "value": "gold"}, "one condition spelled out as an object")
    gold("{'tier': 'gold'}", "the filters written as Python")
    gold('{"tier": {"eq": "gold"}', "a JSON string a brace short")
    gold({"properties": {"tier": "gold"}}, "wrapped as the object's properties")
    gold('{"properties": {"tier": "gold"}}', "wrapped, as a string")
    error, content = mcp("search_objects", {"object_type_id": "customer",
                                            "filters": {"in": [{"tier": "gold"}, {"tier": "silver"}]}})
    check(not error and content["count"] == 4, "in, with each value as an object of one property", content)
    error, content = mcp("search_objects", {"object_type_id": "customer",
                                            "filters": {"in": [{"tier": "gold"}, {"name": "Customer X"}]}})
    check(error and content["status"] == 422, "in over two properties is not guessed", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"tier": ["gold", "silver"]}})
    check(not error and content["count"] == 4, "a list of values for a one-value property is any of them", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": "{'tier': __import__('os')}"})
    check(error and content["status"] == 422, "a Python string that is not a literal is refused, not run", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"teir": "gold"}})
    check(not error and content["count"] == 0 and content["undeclared_properties"] == ["teir"]
          and content["declared_properties"] == ["name", "revenue", "salary", "tier"],
          "a filter on an undeclared property says so beside its empty result", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"tier": "gold"}})
    check("undeclared_properties" not in content, "a declared property: no note", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"gt": {"revenue": 100}}, "limit": "50"})
    check(not error and sorted(r["id"] for r in content["rows"]) == ["cust-0", "cust-2"], "gt first, and a limit as text", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": "{'revenue': {'gt': 100}"})
    check(not error and sorted(r["id"] for r in content["rows"]) == ["cust-0", "cust-2"],
          "Python text lacking its last brace is read", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"field": "revenue", "op": "gt", "value": "100"}})
    check(not error and sorted(r["id"] for r in content["rows"]) == ["cust-0", "cust-2"],
          "a number written as text, on a number property, is the number", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"revenue": "a lot"}})
    check(error and content["status"] == 422 and "compare it with a number" in content["error"],
          "text that is not a number is still refused on a number property", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"tier": "100"}})
    check(not error and content["count"] == 0, "on a string property, digits stay a string", content)
    for shape in ({"salary": {"gt": 1000}}, {"gt": {"salary": 1000}}, {"gt": {"name": "salary", "value": 1000}},
                  '{"salary": 1001}', {"op": "gt", "field": "salary", "value": 1000}):
        error, content = mcp("search_objects", {"object_type_id": "customer", "filters": shape})
        check(error and content["status"] == 403 and content["fields"] == ["salary"],
              "a masked property is refused however the filter is written", {"shape": shape, "content": content})
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"eq": {"tier": "gold"}, "tier": "silver"}})
    check(error and content["status"] == 422 and "given twice" in content["error"], "a condition given twice is refused", content)

    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": "-revenue", "limit": 1})
    check(not error and [r["id"] for r in content["rows"]] == ["cust-2"] and content["count"] == 4
          and content["order_by"] == "-revenue", "order_by -revenue, limit 1: the highest revenue", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": "revenue"})
    check(not error and [r["id"] for r in content["rows"]] == ["cust-1", "cust-0", "cust-2", "cust-x"],
          "ascending, the object with no revenue last", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": {"property": "revenue", "direction": "desc"},
                                            "filters": {"tier": "gold"}})
    check(not error and [r["id"] for r in content["rows"]] == ["cust-2", "cust-0"], "descending as an object, filtered", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": "revenue desc", "limit": 1})
    check(not error and [r["id"] for r in content["rows"]] == ["cust-2"], "'revenue desc' is read as descending", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": "-salary", "limit": 1})
    check(error and content["status"] == 403 and content["fields"] == ["salary"], "no sorting by a masked property", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "order_by": "height"})
    check(error and content["status"] == 422 and "no property 'height'" in content["error"], "an unknown property", content)

    error, missing = mcp("get_object", {"object_id": "Foxtrot"})
    check(error and missing["status"] == 404 and missing["hint"] == ontology_tools.NOT_FOUND_HINT,
          "a missing object: the refusal says how to search by a property", missing)
    error, hidden = mcp("get_object", {"object_id": "cust-0"}, bearer=OUTSIDER)
    check(error and {k: v for k, v in hidden.items() if k != "error"} == {k: v for k, v in missing.items() if k != "error"},
          "an object the caller may not see is refused the same way", hidden)

    # What the file-data eval taught (round 5 of PLAN_FILE_SOURCES_2027-01-01).
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"tier": "gold", "revenue": None}})
    check(not error and content["count"] == 0 and content["null_filters"] == ["revenue"] and "no value" in content["hint"],
          "a null filter that found nothing says what null asks for", content)
    error, content = mcp("search_objects", {"object_type_id": "customer", "filters": {"revenue": None}})
    check(not error and [r["id"] for r in content["rows"]] == ["cust-x"] and "null_filters" not in content,
          "a null filter that found the objects without the value: no note", content)
    for arguments in ({"id": "cust-0"}, {"object_ids": ["cust-0"]}):
        error, content = mcp("get_object", arguments)
        check(not error and content["id"] == "cust-0", f"get_object reads {list(arguments)[0]} as the object's id", content)
    error, content = mcp("get_object", {"object_ids": ["cust-0", "cust-1"]})
    check(error and content["status"] == 422 and content["hint"] == ontology_tools.NOT_FOUND_HINT,
          "two ids are not one object", content)
    error, content = mcp("search_around", {"object_type_id": "customer", "filters": {"tier": "gold"}})
    check(not error and sorted(r["id"] for r in content["rows"]) == ["cust-0", "cust-2"]
          and content["read_as"] == "search_objects" and content["called_as"] == "search_around",
          "search_around with nothing to follow is a search of the type", content)
    error, content = mcp("search_around", {"object_type_id": "customer", "filters": {"salary": {"gt": 1000}}})
    check(error and content["status"] == 403 and content["fields"] == ["salary"],
          "read as a search, it makes every check a search makes", content)
    error, content = mcp("search_around", {"object_type_id": "customer", "link_type_id": "owns", "object_ids": ["cust-0"]})
    check(error and content["status"] == 404 and "search_objects" in content["hint"],
          "a link type that is not there says how to search", content)
    error, content = mcp("aggregate", {"op": "count"})
    check(error and content["status"] == 422 and "search_objects" in content["hint"],
          "a missing object_type_id says how to find one", content)
finally:
    os.environ["AUTH_MODE"] = "local"

ok(client.post("/objects", json={"id": "customer:Delta", "project_id": "small", "object_type_id": "customer",
                                 "properties": {"name": "Customer Delta", "tier": "silver"}}), "a customer keyed by its type")
os.environ["AUTH_MODE"] = "oidc"
try:
    error, content = mcp("get_object", {"object_type_id": "customer", "object_id": "Delta"})
    check(not error and content["id"] == "customer:Delta", "a key without its type, with the type given", content)
    error, content = mcp("get_object", {"object_id": "Delta"})
    check(error and content["status"] == 404, "without the type, a key is not an id", content)
finally:
    os.environ["AUTH_MODE"] = "local"

# --- 4. with an embedding model, semantic_search is offered ---------------------------------------
ok(client.post("/models/gateway/providers", json={
    "id": "hashed", "project_id": "small", "display_name": "Hashed embeddings", "provider_type": "deterministic",
    "configuration": {"embedding_model": "hashed-bag"}}), "embedding provider", 201)
invoke("Describe Alpha")
check("semantic_search" in {tool["function"]["name"] for tool in Fake.requests[0]["tools"]},
      "an embedding model: semantic_search is offered")

print(f"Small-model robustness verified: {passed} checks passed.")
