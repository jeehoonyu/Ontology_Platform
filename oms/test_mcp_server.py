"""`POST /mcp` speaks the Model Context Protocol (A2 of PLAN_AIP_ROUND_2026-12-25).

JSON-RPC 2.0 over streamable HTTP with JSON responses: `initialize`, `notifications/initialized`,
`ping`, `tools/list` and `tools/call` for each of the ontology tools, JSON-RPC errors, and
project tokens under AUTH_MODE=oidc: a token for project alpha reads alpha and nothing of beta,
a view-only token reads but cannot propose, and a proposal stays pending with the object
unchanged. The REST tool routes of `mcp_tools.py` still answer as before.

Run:
  python oms/test_mcp_server.py
"""
import json
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'mcp_server.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import models, models_action  # noqa: E402

# The MCP route accepts only a loopback Host by default (review finding 2), so the client speaks
# to "localhost" rather than TestClient's "testserver".
client = TestClient(app, base_url="http://localhost")
passed = 0


def ok(response, label, expect=200):
    global passed
    success = response.status_code == expect or (expect == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {json.dumps(payload, default=str)[:1500] if payload is not None else ''}"
    passed += 1


# --- fixture, as the local administrator ----------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "mcp-org", "display_name": "MCP Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "mcp-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "customer type")
ok(client.post("/object-types", json={"id": "beta_secret", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")
for i in range(4):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver", "salary": 500000 + i}}), f"customer {i}")
ok(client.post("/objects", json={"id": "beta-1", "project_id": "beta", "object_type_id": "beta_secret",
                                 "properties": {"code": "BETA-TOP-SECRET"}}), "beta object")
ok(client.post("/action-types", json={
    "id": "flag_customer", "display_name": "Flag customer", "project_id": "alpha",
    "parameters": {"customer_id": {"type": "string", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "customer", "object_id": "$customer_id", "set": {"tier": "flagged"}}]},
}), "action type")
ok(client.post("/action-types", json={"id": "beta_action", "display_name": "Beta action", "project_id": "beta",
                                      "parameters": {}, "rules": {"object_mutations": []}}), "beta action")
ok(client.post("/ontology-functions", json={"id": "customer_count", "display_name": "Count", "kind": "compute",
                                            "object_type_id": "customer",
                                            "expression": {"type": "aggregate", "op": "count"}}), "function", 201)
ok(client.post("/ontology-functions", json={"id": "beta_count", "display_name": "Beta count", "kind": "compute",
                                            "object_type_id": "beta_secret",
                                            "expression": {"type": "aggregate", "op": "count"}}), "beta function", 201)
ok(client.post("/admin/service-accounts", json={"id": "mcp-bot", "display_name": "MCP bot", "organization_id": "mcp-org"}),
   "service account", 201)


def token(*scopes):
    return ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "mcp-bot",
                                                 "scopes": list(scopes)}), f"token {scopes}", 201)["token"]


READER = token("project:alpha:view")
RUNNER = token("project:alpha:view", "project:alpha:execute")
EDITOR = token("project:alpha:view", "project:alpha:edit")
BETA = token("project:beta:view")

# The REST tool surface is unchanged (local mode, administrator).
rest = ok(client.get("/mcp/tools"), "REST catalog")
check({"search_foundry_ontology", "query_foundry_objects"} <= {t["name"] for t in rest["tools"]}, "REST tools unchanged", rest)

os.environ["AUTH_MODE"] = "oidc"
counter = {"id": 0}


def rpc(method, params=None, bearer=READER, notify=False, expect=200, **query):
    body = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        body["params"] = params
    if not notify:
        counter["id"] += 1
        body["id"] = counter["id"]
    response = client.post("/mcp", json=body, params=query or None,
                           headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json, text/event-stream"})
    return ok(response, method, expect)


def call(name, arguments, bearer=READER, **query):
    reply = rpc("tools/call", {"name": name, "arguments": arguments}, bearer=bearer, **query)
    check("result" in reply and reply["jsonrpc"] == "2.0", f"tools/call {name} is a JSON-RPC result", reply)
    return reply["result"]


try:
    # --- the handshake ------------------------------------------------------------------------
    init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "test-client", "version": "1"}})
    check(init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"]
          and init["result"]["serverInfo"]["name"] == "ontology-platform", "initialize", init)
    old = rpc("initialize", {"protocolVersion": "2024-01-01", "capabilities": {}})
    check(old["result"]["protocolVersion"] == "2025-06-18", "an unknown version is answered with ours", old)
    response = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                           headers={"Authorization": f"Bearer {READER}"})
    check(response.status_code == 202 and not response.content, "a notification is accepted with no body", response.text)
    check(rpc("ping")["result"] == {}, "ping")
    listed = rpc("tools/list")["result"]["tools"]
    check(sorted(t["name"] for t in listed) == ["aggregate", "get_object", "propose_action", "run_function",
                                                "search_around", "search_objects", "semantic_search"],
          "tools/list names the seven tools", listed)
    check(all(t["inputSchema"]["type"] == "object" and t["description"] for t in listed), "each tool has a JSON Schema", listed)

    # --- each tool, with a read-only alpha token ---------------------------------------------
    discovered = call("search_objects", {})
    check(not discovered["isError"] and [t["id"] for t in discovered["structuredContent"]["object_types"]] == ["customer"]
          and [a["id"] for a in discovered["structuredContent"]["action_types"]] == ["flag_customer"],
          "discovery lists alpha's types and actions only", discovered)
    check(discovered["structuredContent"]["object_types"][0]["masked_properties"] == ["salary"], "and says what is masked")
    found = call("search_objects", {"object_type_id": "customer", "filters": {"tier": "gold"}, "limit": 5})
    rows = found["structuredContent"]["rows"]
    check({r["id"] for r in rows} == {"cust-0", "cust-2"} and all(r["properties"]["salary"] == "***" for r in rows),
          "search_objects filters and masks", found)
    check(json.loads(found["content"][0]["text"])["count"] == 2 and found["content"][0]["type"] == "text",
          "the text block carries the same JSON", found["content"])
    check({"type": "ontology_object", "id": "cust-0"} in found["structuredContent"]["citations"], "results cite ids", found)
    one = call("get_object", {"object_id": "cust-1"})
    check(one["structuredContent"]["properties"]["salary"] == "***" and one["structuredContent"]["project_id"] == "alpha",
          "get_object is masked", one)
    agg = call("aggregate", {"object_type_id": "customer", "op": "count", "group_by": "tier"})
    check({g["group"]: g["count"] for g in agg["structuredContent"]["groups"]} == {"gold": 2, "silver": 2}, "aggregate", agg)
    refused = call("aggregate", {"object_type_id": "customer", "op": "max", "field": "salary"})
    check(refused["isError"] and refused["structuredContent"]["status"] == 403, "a bound over a masked property is refused", refused)
    # F1 (PLAN_EVALS_ROUND_2026-12-28): running a function needs execute, as the REST route does.
    viewer_run = call("run_function", {"function_id": "customer_count"})
    check(viewer_run["isError"] and viewer_run["structuredContent"]["status"] == 403,
          "a view-only token cannot run a function", viewer_run)
    fn = call("run_function", {"function_id": "customer_count"}, bearer=RUNNER)
    check(not fn["isError"] and fn["structuredContent"]["output"] == 4, "run_function with execute", fn)
    denied = call("propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-0"}})
    check(denied["isError"] and denied["structuredContent"]["status"] == 403, "a view-only token cannot propose", denied)
    proposal = call("propose_action", {"action_type_id": "flag_customer", "parameters": {"customer_id": "cust-0"},
                                       "reason": "from an MCP client"}, bearer=EDITOR)
    approval_id = proposal["structuredContent"]["approval_request_id"]
    check(not proposal["isError"] and proposal["structuredContent"]["status"] == "PENDING", "an edit token proposes", proposal)
    invalid = call("propose_action", {"action_type_id": "flag_customer", "parameters": {}}, bearer=EDITOR)
    check(invalid["isError"] and invalid["structuredContent"]["validation_errors"], "invalid parameters are refused", invalid)
    db = SessionLocal()
    approval = db.get(models_action.ApprovalRequest, approval_id)
    check(approval.status == "PENDING" and approval.project_id == "alpha" and "MCP" in (approval.reason or "").upper(),
          "the approval request is pending in alpha", approval.__dict__)
    check(db.get(models.ObjectInstance, "cust-0").properties["tier"] == "gold", "the object is unchanged")
    check(db.query(models_action.ApprovalRequest).count() == 1, "the refused proposals left nothing behind")
    db.close()

    # --- a token for alpha cannot read beta, and the reverse --------------------------------
    for name, arguments in (("get_object", {"object_id": "beta-1"}), ("search_objects", {"object_type_id": "beta_secret"}),
                            ("aggregate", {"object_type_id": "beta_secret"}), ("run_function", {"function_id": "beta_count"}),
                            ("propose_action", {"action_type_id": "beta_action"})):
        result = call(name, arguments, bearer=EDITOR)
        check(result["isError"] and result["structuredContent"]["status"] == 404
              and "BETA-TOP-SECRET" not in json.dumps(result), f"alpha's token cannot reach beta through {name}", result)
    scoped = rpc("tools/call", {"name": "search_objects", "arguments": {}}, bearer=READER, project_id="beta")
    check(scoped["error"]["code"] == -32602, "a session confined to a project the token cannot read is refused", scoped)
    beta_view = call("search_objects", {}, bearer=BETA)
    check([t["id"] for t in beta_view["structuredContent"]["object_types"]] == ["beta_secret"], "beta's token sees beta only", beta_view)
    check(call("get_object", {"object_id": "cust-0"}, bearer=BETA)["isError"], "beta's token cannot read alpha")
    check(call("search_objects", {"object_type_id": "customer", "project_id": "beta"}, bearer=EDITOR)["isError"],
          "a project_id argument cannot move a type to another project")

    # --- JSON-RPC errors ---------------------------------------------------------------------
    auth = {"Authorization": f"Bearer {READER}", "Content-Type": "application/json"}
    parse = ok(client.post("/mcp", content=b"{not json", headers=auth), "parse error", 400)
    check(parse["error"]["code"] == -32700 and parse["id"] is None, "a parse error is -32700", parse)
    batch = ok(client.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}], headers=auth), "batch", 400)
    check(batch["error"]["code"] == -32600, "a batch is refused with -32600", batch)
    bad = ok(client.post("/mcp", json={"id": 7, "method": "ping"}, headers=auth), "no jsonrpc", 400)
    check(bad["error"]["code"] == -32600 and bad["id"] == 7, "a message without jsonrpc 2.0 is -32600", bad)
    unknown = rpc("resources/list")
    check(unknown["error"]["code"] == -32601, "an unknown method is -32601", unknown)
    no_tool = rpc("tools/call", {"name": "drop_database", "arguments": {}})
    check(no_tool["error"]["code"] == -32602, "an unknown tool is -32602", no_tool)
    bad_args = rpc("tools/call", {"name": "get_object", "arguments": "cust-0"})
    check(bad_args["error"]["code"] == -32602, "arguments that are not an object are -32602", bad_args)
    missing = call("get_object", {})
    check(missing["isError"] and missing["structuredContent"]["status"] == 422, "a missing argument is a tool error", missing)
    # F1: an error that is not an HTTP refusal (a database error, say) is a JSON-RPC error with the
    # request's id and nothing written, not a 500.
    from app import ontology_tools  # noqa: E402
    from sqlalchemy.exc import OperationalError  # noqa: E402
    real_search = ontology_tools._DISPATCH["search_objects"]

    def broken(_ctx, _args):
        raise OperationalError("SELECT 1", {}, Exception("database is gone"))
    ontology_tools._DISPATCH["search_objects"] = broken
    try:
        failed = rpc("tools/call", {"name": "search_objects", "arguments": {}})
    finally:
        ontology_tools._DISPATCH["search_objects"] = real_search
    check(failed["error"]["code"] == -32603 and failed["id"] == counter["id"] and "database is gone" not in json.dumps(failed),
          "a database error is a JSON-RPC internal error with the request's id", failed)
    check(not call("search_objects", {})["isError"], "the next call works")

    # --- transport -----------------------------------------------------------------------------
    check(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401, "no token: 401")
    check(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                      headers={"Authorization": "Bearer not-a-token"}).status_code == 401, "a wrong token: 401")
    check(client.get("/mcp", headers={"Authorization": f"Bearer {READER}"}).status_code == 405, "GET opens no stream: 405")
    evil = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                       headers={"Authorization": f"Bearer {READER}", "Origin": "http://evil.example"})
    check(evil.status_code == 403, "a foreign Origin is refused", evil.text)
    os.environ["MCP_ALLOWED_ORIGINS"] = "http://evil.example"
    check(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                      headers={"Authorization": f"Bearer {READER}", "Origin": "http://evil.example"}).status_code == 200,
          "an Origin listed in MCP_ALLOWED_ORIGINS is accepted")
    os.environ.pop("MCP_ALLOWED_ORIGINS")

    # Review finding 2: DNS rebinding sends Host and Origin both as the attacker's name; the
    # server's "own" origin is no longer taken from Host, and Host itself must be expected.
    def ping(headers):
        return client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                           headers={"Authorization": f"Bearer {READER}", **headers})
    rebound = ping({"Host": "evil.example", "Origin": "http://evil.example"})
    check(rebound.status_code == 403, "a rebound request (Host and Origin both evil.example) is refused", rebound.text)
    check(ping({"Host": "evil.example:8000", "Origin": "http://evil.example:8000"}).status_code == 403,
          "a rebound request on another port is refused")
    check(ping({"Host": "evil.example"}).status_code == 403, "an unexpected Host without Origin is refused")
    for origin in ("http://localhost:5173", "http://127.0.0.1:3000", "http://[::1]:8080", "https://localhost"):
        check(ping({"Origin": origin}).status_code == 200, f"a loopback Origin {origin} is accepted")
    check(ping({"Origin": "http://localhost.evil.example"}).status_code == 403, "a look-alike Origin is refused")
    check(ping({"Origin": "null"}).status_code == 403, "an opaque Origin is refused")
    check(ping({"Host": "127.0.0.1:8000"}).status_code == 200 and ping({"Host": "[::1]:8000"}).status_code == 200,
          "loopback Hosts with a port are accepted")
    os.environ["MCP_ALLOWED_HOSTS"] = "mcp.example.com"
    check(ping({"Host": "mcp.example.com"}).status_code == 200, "a Host in MCP_ALLOWED_HOSTS is accepted")
    check(ping({"Host": "mcp.example.com", "Origin": "https://mcp.example.com"}).status_code == 403,
          "an allowed Host does not make its own name an allowed Origin")
    os.environ.pop("MCP_ALLOWED_HOSTS")
    os.environ["PUBLIC_BASE_URL"] = "https://ontology.example.org"
    check(ping({"Host": "ontology.example.org"}).status_code == 200, "the PUBLIC_BASE_URL host is accepted")
    os.environ.pop("PUBLIC_BASE_URL")
    check(ping({"Host": "ontology.example.org"}).status_code == 403, "and refused once PUBLIC_BASE_URL is unset")
finally:
    os.environ["AUTH_MODE"] = "local"

print(f"MCP server verified: {passed} checks passed.")
