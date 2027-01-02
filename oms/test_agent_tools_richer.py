"""Richer agent tools: filter operators, search_around and semantic_search (N5 of PLAN_EVALS_ROUND_2026-12-28).

Through `POST /mcp` with project tokens under AUTH_MODE=oidc, and through an agent that asks a
fake OpenAI-compatible model server on 127.0.0.1:

- `search_objects` and `aggregate` filters: eq (the plain form still works), ne, lt, lte, gt,
  gte, contains (case-insensitive; an element of a list property) and in, checked against each
  property's declared type; a wrong operator or operand is a tool error the model can read;
- a masked property is refused as a filter whatever the operator or operand, with one and the
  same refusal, so neither its values nor its type can be probed;
- `search_around` both ways along a link type, a link between a type and itself, filters and
  masking on the linked objects, and another project's links, objects and link types left out;
- `semantic_search` ranks with the project's embedding provider, needs `execute` (a view-only
  caller is refused), answers 409 in a project with no provider, and never shows a masked value;
- `tools/list` names the new tools; an agent's model calls `search_around` and gets its answer.

Run:
  python oms/test_agent_tools_richer.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'agent_tools_richer.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)
os.environ["FAKE_LLM_KEY"] = "fake-key-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import models, ontology_tools  # noqa: E402

client = TestClient(app, base_url="http://localhost")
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
        Fake.requests.append({"path": self.path, "body": body})
        reply = Fake.script.pop(0) if Fake.script else final_message("(no script)")
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
FAKE_URL = f"http://127.0.0.1:{server.server_address[1]}/v1"

# --- fixture, as the local administrator ----------------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "n5-org", "display_name": "N5 Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "n5-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "amount": {"type": "number"}, "age": {"type": "integer"},
    "active": {"type": "boolean"}, "tags": {"type": "array"}, "joined": {"type": "string"},
    "salary": {"type": "number", "sensitive": True}}}), "customer type")
ok(client.post("/object-types", json={"id": "order", "display_name": "Order", "project_id": "alpha", "properties": {
    "code": {"type": "string"}, "total": {"type": "number"}, "status": {"type": "string"},
    "cost": {"type": "number", "sensitive": True}}}), "order type")
ok(client.post("/object-types", json={"id": "patient", "display_name": "Patient", "project_id": "alpha", "properties": {
    "name": {"type": "string", "sensitive": True}, "ward": {"type": "string"}}}), "patient type")
ok(client.post("/object-types", json={"id": "beta_thing", "display_name": "Beta thing", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")

CUSTOMERS = [
    ("Acme Corporation", "gold", 120.5, 30, True, ["vip", "east"], "2024-01-15"),
    ("Globex Industries", "silver", 80, 45, False, ["west"], "2023-06-01"),
    ("Initech Software", "gold", 300, 22, True, ["east"], "2025-03-10"),
    ("Umbrella Health", "bronze", 50, 60, True, [], "2022-11-30"),
    ("Stark Energy", "silver", 210, 38, False, ["VIP"], "2024-08-20"),
    ("Wayne Logistics", "gold", 95, 51, True, ["north"], "2021-02-02"),
]
SALARIES = [918271 + i for i in range(len(CUSTOMERS))]
for i, (name, tier, amount, age, active, tags, joined) in enumerate(CUSTOMERS):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer", "properties": {
        "name": name, "tier": tier, "amount": amount, "age": age, "active": active, "tags": tags, "joined": joined,
        "salary": SALARIES[i]}}), f"customer {i}")
COSTS = [771231 + i for i in range(8)]
for i in range(8):
    ok(client.post("/objects", json={"id": f"ord-{i}", "project_id": "alpha", "object_type_id": "order", "properties": {
        "code": f"O-{i}", "total": 10 * (i + 1), "status": "open" if i % 2 == 0 else "closed", "cost": COSTS[i]}}),
       f"order {i}")
ok(client.post("/objects", json={"id": "pat-1", "project_id": "alpha", "object_type_id": "patient",
                                 "properties": {"name": "Zelda Quixote", "ward": "cardiology north"}}), "patient")
ok(client.post("/objects", json={"id": "beta-1", "project_id": "beta", "object_type_id": "beta_thing",
                                 "properties": {"code": "BETA-TOP-SECRET"}}), "beta object")
for link_id, source, target, cardinality in (("placed", "customer", "order", "ONE_TO_MANY"),
                                            ("refers", "customer", "customer", "MANY_TO_MANY")):
    ok(client.post("/link-types", json={"id": link_id, "display_name": link_id.title(), "project_id": "alpha",
                                        "source_object_type_id": source, "target_object_type_id": target,
                                        "cardinality": cardinality}), f"link type {link_id}")
ok(client.post("/link-types", json={"id": "beta_link", "display_name": "Beta link", "project_id": "beta",
                                    "source_object_type_id": "beta_thing", "target_object_type_id": "beta_thing",
                                    "cardinality": "MANY_TO_MANY"}), "beta link type")
for link_type, source, target in (("placed", "cust-0", "ord-0"), ("placed", "cust-0", "ord-1"), ("placed", "cust-0", "ord-2"),
                                  ("placed", "cust-1", "ord-3"), ("placed", "cust-2", "ord-4"),
                                  ("refers", "cust-0", "cust-1"), ("refers", "cust-2", "cust-0")):
    ok(client.post("/links", json={"project_id": "alpha", "link_type_id": link_type, "source_object_id": source,
                                   "target_object_id": target}), f"link {link_type} {source}->{target}")
# Rows the routes would refuse, written straight to the store: an order recorded in beta that an
# alpha link points at, and a link recorded in beta between two alpha objects.
with SessionLocal() as db:
    db.add(models.ObjectInstance(id="ord-beta", project_id="beta", object_type_id="order",
                                 properties={"code": "BETA-ORDER", "total": 999, "status": "open"},
                                 lineage={}, created_at=1, updated_at=1))
    db.flush()
    db.add(models.LinkInstance(id="leak-1", project_id="alpha", link_type_id="placed", source_object_id="cust-0",
                               target_object_id="ord-beta", properties={}, created_at=1))
    db.add(models.LinkInstance(id="leak-2", project_id="beta", link_type_id="placed", source_object_id="cust-1",
                               target_object_id="ord-5", properties={}, created_at=1))
    db.commit()

ok(client.post("/models/gateway/providers", json={
    "id": "alpha_embed", "project_id": "alpha", "display_name": "Alpha hashed", "provider_type": "deterministic",
    "configuration": {"embedding_model": "hashed-bag"}}), "alpha embedding provider", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "fake", "project_id": "alpha", "display_name": "Fake model", "provider_type": "openai_compatible",
    "base_url": FAKE_URL, "secret_ref": "FAKE_LLM_KEY",
    "configuration": {"external_calls_enabled": True, "default_model": "fake-model"}}), "chat provider", 201)
ok(client.post("/agents", json={"id": "navigator", "display_name": "Navigator", "project_id": "alpha",
                                "allowed_object_types": ["customer", "order"], "allowed_actions": []}), "agent")
ok(client.put("/aip/agents/navigator/tools", json={"tools": [], "model_provider_id": "fake", "model_name": "fake-model"}),
   "agent tools")
ok(client.post("/admin/service-accounts", json={"id": "n5-bot", "display_name": "N5 bot", "organization_id": "n5-org"}),
   "service account", 201)


def token(*scopes):
    return ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "n5-bot",
                                                 "scopes": list(scopes)}), f"token {scopes}", 201)["token"]


READER = token("project:alpha:view")
RUNNER = token("project:alpha:view", "project:alpha:edit", "project:alpha:execute")
BETA = token("project:beta:view", "project:beta:execute")

os.environ["AUTH_MODE"] = "oidc"
counter = {"id": 0}


def call(name, arguments, bearer=READER):
    counter["id"] += 1
    reply = ok(client.post("/mcp", json={"jsonrpc": "2.0", "id": counter["id"], "method": "tools/call",
                                         "params": {"name": name, "arguments": arguments}},
                           headers={"Authorization": f"Bearer {bearer}"}), f"tools/call {name}")
    return reply["result"]


def found(arguments, name="search_objects", bearer=READER):
    result = call(name, arguments, bearer)
    check(not result["isError"], f"{name} {arguments} answers", result)
    return result["structuredContent"]


def ids(arguments, name="search_objects", bearer=READER):
    return sorted(row["id"] for row in found({"limit": 50, **arguments}, name, bearer)["rows"])


def refused(arguments, name="search_objects", bearer=READER, status=422, says=""):
    result = call(name, arguments, bearer)
    content = result["structuredContent"]
    check(result["isError"] and content.get("status") == status and says.lower() in str(content.get("error")).lower(),
          f"{name} {arguments} is refused with {status} saying '{says}'", result)
    return content


def cust(*numbers):
    return sorted(f"cust-{n}" for n in numbers)


try:
    # --- tools/list ------------------------------------------------------------------------
    listed = ok(client.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"},
                            headers={"Authorization": f"Bearer {READER}"}), "tools/list")["result"]["tools"]
    by_name = {tool["name"]: tool for tool in listed}
    check({"search_around", "semantic_search"} <= set(by_name), "tools/list names search_around and semantic_search", listed)
    check(by_name["search_around"]["inputSchema"]["required"] == ["object_type_id", "object_ids", "link_type_id"]
          and by_name["search_around"]["inputSchema"]["properties"]["object_ids"]["maxItems"] == ontology_tools.SEEDS_MAX
          and by_name["semantic_search"]["inputSchema"]["required"] == ["object_type_id", "query"],
          "their schemas name what they need", by_name)
    filter_schema = by_name["search_objects"]["inputSchema"]["properties"]["filters"]
    operator_schema = filter_schema["additionalProperties"]["anyOf"][1]
    check(sorted(operator_schema["properties"]) == sorted(["eq", "ne", "lt", "lte", "gt", "gte", "contains", "in"])
          and operator_schema["additionalProperties"] is False, "the filter schema lists the operators", filter_schema)
    for tool in listed:
        check(len(json.dumps(tool)) < 6000, f"{tool['name']}'s definition stays small", len(json.dumps(tool)))

    # --- discovery names the link types search_around follows -----------------------------------
    discovered = found({})
    check([row["id"] for row in discovered["link_types"]] == ["placed", "refers"]
          and discovered["link_types"][0]["source_object_type_id"] == "customer"
          and discovered["link_types"][0]["target_object_type_id"] == "order",
          "discovery lists alpha's link types, not beta's", discovered["link_types"])

    # --- 1. search_objects operators --------------------------------------------------------
    check(ids({"object_type_id": "customer", "filters": {"tier": "gold"}}) == cust(0, 2, 5), "plain equality still works")
    check(ids({"object_type_id": "customer", "filters": {"tier": {"eq": "gold"}}}) == cust(0, 2, 5), "eq")
    check(ids({"object_type_id": "customer", "filters": {"tier": {"ne": "gold"}}}) == cust(1, 3, 4), "ne")
    check(ids({"object_type_id": "customer", "filters": {"amount": {"lt": 95}}}) == cust(1, 3), "lt")
    check(ids({"object_type_id": "customer", "filters": {"amount": {"lte": 95}}}) == cust(1, 3, 5), "lte")
    check(ids({"object_type_id": "customer", "filters": {"amount": {"gt": 120.5}}}) == cust(2, 4), "gt")
    check(ids({"object_type_id": "customer", "filters": {"amount": {"gte": 120.5}}}) == cust(0, 2, 4), "gte")
    check(ids({"object_type_id": "customer", "filters": {"amount": {"gte": 80, "lt": 210}}}) == cust(0, 1, 5),
          "a range: both operators hold")
    check(ids({"object_type_id": "customer", "filters": {"age": {"gt": 40}}}) == cust(1, 3, 5), "an integer property")
    check(ids({"object_type_id": "customer", "filters": {"age": {"lte": 30.0}}}) == cust(0, 2),
          "an integer property compares with a float")
    check(ids({"object_type_id": "customer", "filters": {"joined": {"gte": "2024-01-01"}}}) == cust(0, 2, 4),
          "strings compare as text, so ISO dates order")
    check(ids({"object_type_id": "customer", "filters": {"name": {"contains": "CORP"}}}) == cust(0),
          "contains is case-insensitive")
    check(ids({"object_type_id": "customer", "filters": {"tags": {"contains": "vip"}}}) == cust(0, 4),
          "contains on a list property matches an element, case-insensitively")
    check(ids({"object_type_id": "customer", "filters": {"tier": {"in": ["gold", "bronze"]}}}) == cust(0, 2, 3, 5), "in")
    check(ids({"object_type_id": "customer", "filters": {"age": {"in": [22, 60]}}}) == cust(2, 3), "in with numbers")
    check(ids({"object_type_id": "customer", "filters": {"active": False}}) == cust(1, 4), "a boolean")
    check(ids({"object_type_id": "customer", "filters": {"tier": "gold", "amount": {"gt": 100}}}) == cust(0, 2),
          "equality and a range together")
    page = found({"object_type_id": "customer", "filters": {"amount": {"gt": 90}}, "limit": 2})
    check(page["count"] == 4 and page["returned"] == 2 and len(page["rows"]) == 2, "count is the total, rows the page", page)
    check(ids({"object_type_id": "customer", "filters": {"undeclared": {"gt": 1}}}) == [],
          "an undeclared property takes any operator and matches nothing")

    saved_scan_max = ontology_tools.SCAN_MAX
    ontology_tools.SCAN_MAX = 3
    try:
        capped = found({"object_type_id": "customer", "filters": {"amount": {"gt": 0}}})
        check(capped["scan_truncated"] is True and capped["scanned"] == 3 and capped["count"] == 3,
              "a non-equality filter reads at most SCAN_MAX rows, and says so", capped)
    finally:
        ontology_tools.SCAN_MAX = saved_scan_max
    check("scan_truncated" not in found({"object_type_id": "customer", "filters": {"amount": {"gt": 0}}}),
          "an answer read whole does not claim to be cut")

    # Each mistake comes back as a tool error a model can read.
    refused({"object_type_id": "customer", "filters": {"amount": {"between": [1, 2]}}}, says="unknown operator between")
    # A number written as text, on a number property, is the number (modules eval of
    # PLAN_FILE_SOURCES_2027-01-02); text that is not a number is still refused.
    as_text = call("search_objects", {"object_type_id": "customer", "filters": {"amount": {"gt": "100"}}})
    check(not as_text["isError"] and as_text["structuredContent"]["count"] == 3,
          "'100' on a number property is read as 100", as_text)
    as_text = call("search_objects", {"object_type_id": "customer", "filters": {"age": "30"}})
    check(not as_text["isError"] and [row["id"] for row in as_text["structuredContent"]["rows"]] == ["cust-0"],
          "'30' on an integer property is read as 30", as_text)
    refused({"object_type_id": "customer", "filters": {"age": "thirty"}}, says="compare it with a number")
    refused({"object_type_id": "customer", "filters": {"amount": {"contains": "1"}}}, says="contains' needs a string or list")
    refused({"object_type_id": "customer", "filters": {"active": {"lt": 1}}}, says="needs a number or string property")
    refused({"object_type_id": "customer", "filters": {"active": "true"}}, says="true or false")
    refused({"object_type_id": "customer", "filters": {"amount": {"lt": None}}}, says="needs a number or a string")
    # A list for a one-value property is read as "in" (file-data eval, test_small_model_robustness);
    # for a list property it could mean either, so it is refused.
    refused({"object_type_id": "customer", "filters": {"tags": ["vip"]}}, says='{"in": [...]}')
    refused({"object_type_id": "customer", "filters": {"tier": []}}, says="non-empty list")
    refused({"object_type_id": "customer", "filters": {"tier": {"in": []}}}, says="non-empty list")
    refused({"object_type_id": "customer", "filters": {"tier": {}}}, says="empty")
    refused({"object_type_id": "customer", "filters": {"tags": "vip"}}, says="use 'contains'")
    refused({"object_type_id": "customer", "filters": "tier=gold"}, says="filters must be an object")
    too_wide = refused({"object_type_id": "customer", "filters": {"tier": {"in": ["x"] * 101}}}, says="at most 100")
    check(too_wide.get("field") == "tier", "the refusal names the property", too_wide)

    # aggregate takes the same filters.
    count = found({"object_type_id": "customer", "op": "count", "filters": {"amount": {"gt": 100}}}, "aggregate")
    check(count["value"] == 3, "aggregate counts with a range", count)
    total = found({"object_type_id": "customer", "op": "sum", "field": "amount",
                   "filters": {"tier": "gold", "age": {"lt": 40}}}, "aggregate")
    check(total["value"] == 420.5 and total["count"] == 2, "aggregate sums with equality and a range", total)
    grouped = found({"object_type_id": "customer", "op": "count", "group_by": "tier",
                     "filters": {"name": {"contains": "e"}}}, "aggregate")
    check({g["group"]: g["count"] for g in grouped["groups"]} == {"gold": 3, "silver": 2, "bronze": 1},
          "aggregate groups after a contains filter", grouped)
    refused({"object_type_id": "customer", "op": "count", "filters": {"age": {"gt": "x"}}}, "aggregate",
            says="compare it with a number")

    # --- 2. masked properties cannot be probed through a filter -------------------------------
    rows = found({"object_type_id": "customer", "filters": {"tier": "gold"}})["rows"]
    check(all(row["properties"]["salary"] == "***" for row in rows), "a masked value reads as ***", rows)
    probes = [{"salary": SALARIES[0]}, {"salary": {"gt": 900000}}, {"salary": {"gt": 999999999}},
              {"salary": {"contains": "x"}}, {"salary": {"lt": "abc"}}, {"salary": {"between": 1}},
              {"salary": {"in": [SALARIES[0], SALARIES[1]]}}, {"properties": {"contains": "9"}}]
    answers = [refused({"object_type_id": "customer", "filters": probe}, status=403, says="masked") for probe in probes]
    check(all({k: v for k, v in answer.items() if k != "fields"} == {k: v for k, v in answers[0].items() if k != "fields"}
              for answer in answers), "every probe of a masked property, true, false or ill-typed, gets the same refusal",
          answers)
    refused({"object_type_id": "customer", "op": "count", "filters": {"salary": {"gt": 1}}}, "aggregate", status=403,
            says="masked")
    sent = json.dumps(answers)
    check(not any(str(value) in sent for value in SALARIES), "no refusal repeats a salary")

    # --- 3. search_around ---------------------------------------------------------------------
    out = found({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed"}, "search_around")
    check(sorted(row["id"] for row in out["rows"]) == ["ord-0", "ord-1", "ord-2"] and out["direction"] == "outgoing"
          and out["object_type_id"] == "order" and all(row["linked_from"] == ["cust-0"] for row in out["rows"]),
          "outgoing: the customer's orders, not an order recorded in beta", out)
    check(all(row["properties"]["cost"] == "***" for row in out["rows"]), "the linked objects are masked", out["rows"])
    check(not any(str(cost) in json.dumps(out) for cost in COSTS) and "BETA-ORDER" not in json.dumps(out),
          "no masked cost and nothing of beta in the answer")
    check(ids({"object_type_id": "customer", "object_ids": ["cust-0", "cust-1", "cust-2"], "link_type_id": "placed",
               "filters": {"total": {"gte": 20}, "status": "open"}}, "search_around") == ["ord-2", "ord-4"],
          "filters apply to the linked objects")
    paged = found({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed", "limit": 2},
                  "search_around")
    check(paged["count"] == 3 and paged["returned"] == 2 and len(paged["rows"]) == 2, "limit pages the linked objects", paged)
    back = found({"object_type_id": "order", "object_ids": ["ord-3", "ord-4"], "link_type_id": "placed"}, "search_around")
    check(back["direction"] == "incoming" and back["object_type_id"] == "customer"
          and {row["id"]: row["linked_from"] for row in back["rows"]} == {"cust-1": ["ord-3"], "cust-2": ["ord-4"]},
          "incoming: from orders back to their customers", back)
    check(ids({"object_type_id": "customer", "object_ids": ["cust-1"], "link_type_id": "placed"}, "search_around")
          == ["ord-3"], "a link recorded in beta is not followed")
    check(ids({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "refers"}, "search_around")
          == cust(1, 2), "a link between a type and itself goes both ways by default")
    check(ids({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "refers", "direction": "outgoing"},
              "search_around") == cust(1), "outgoing only")
    check(ids({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "refers", "direction": "incoming"},
              "search_around") == cust(2), "incoming only")
    strangers = found({"object_type_id": "customer", "object_ids": ["beta-1", "nope", "cust-3"], "link_type_id": "placed"},
                      "search_around")
    check(strangers["missing_object_ids"] == ["beta-1", "nope"] and strangers["count"] == 0,
          "another project's object and a missing one read the same", strangers)
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed",
             "filters": {"cost": {"gt": 1}}}, "search_around", status=403, says="masked")
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed",
             "filters": {"total": {"gt": "one"}}}, "search_around", says="compare it with a number")
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed", "direction": "incoming"},
            "search_around", says="it is followed outgoing")
    refused({"object_type_id": "order", "object_ids": ["ord-0"], "link_type_id": "refers"}, "search_around",
            says="does not connect")
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "beta_link"}, "search_around",
            status=404, says="link type 'beta_link' not found")
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "no_such"}, "search_around",
            status=404, says="link type 'no_such' not found")
    refused({"object_type_id": "beta_thing", "object_ids": ["beta-1"], "link_type_id": "beta_link"}, "search_around",
            status=404, says="not found")
    refused({"object_type_id": "customer", "object_ids": [f"c{i}" for i in range(51)], "link_type_id": "placed"},
            "search_around", says="at most 50")
    refused({"object_type_id": "customer", "object_ids": [], "link_type_id": "placed"}, "search_around",
            says="non-empty list")
    beta_side = found({"object_type_id": "beta_thing", "object_ids": ["beta-1"], "link_type_id": "beta_link"},
                      "search_around", bearer=BETA)
    check(beta_side["count"] == 0 and beta_side["link_type_id"] == "beta_link", "beta reads its own link type", beta_side)
    refused({"object_type_id": "customer", "object_ids": ["cust-0"], "link_type_id": "placed"}, "search_around",
            bearer=BETA, status=404, says="not found")

    # --- 4. semantic_search ----------------------------------------------------------------------
    refused({"object_type_id": "customer", "query": "globex industries"}, "semantic_search", status=403, says="execute")
    ranked = found({"object_type_id": "customer", "query": "globex industries", "limit": 3}, "semantic_search", RUNNER)
    check(ranked["rows"][0]["id"] == "cust-1" and ranked["rows"][0]["title"] == "Globex Industries"
          and len(ranked["rows"]) == 3 and ranked["model"] == "hashed-bag" and ranked["candidates"] == 6
          and ranked["rows"][0]["score"] >= ranked["rows"][1]["score"] >= ranked["rows"][2]["score"],
          "semantic_search ranks the type's objects, best first, with titles", ranked)
    check(not any(str(value) in json.dumps(ranked) for value in SALARIES), "no salary in a semantic answer")
    patients = found({"object_type_id": "patient", "query": "Zelda Quixote cardiology"}, "semantic_search", RUNNER)
    check(patients["rows"][0]["id"] == "pat-1" and patients["rows"][0]["title"] == "pat-1"
          and "Zelda" not in json.dumps(patients["rows"]), "a masked name is never a title", patients)
    refused({"object_type_id": "beta_thing", "query": "code"}, "semantic_search", bearer=BETA, status=409,
            says="no embedding provider")
    refused({"object_type_id": "beta_thing", "query": "code"}, "semantic_search", bearer=RUNNER, status=404, says="not found")
    refused({"object_type_id": "customer", "query": "   "}, "semantic_search", bearer=RUNNER, says="query is required")
    refused({"object_type_id": "customer", "query": "x" * 2001}, "semantic_search", bearer=RUNNER, says="at most 2000")

    # --- 5. an agent's model calls search_around -------------------------------------------------
    Fake.requests = []
    Fake.script = [
        tool_message(tool_call("s1", "search_around", {"object_type_id": "customer", "object_ids": ["cust-0"],
                                                       "link_type_id": "placed", "filters": {"total": {"gte": 20}}})),
        final_message("Acme has two orders of 20 or more: [ord-1] [ord-2]."),
    ]
    run = ok(client.post("/aip/agents/navigator/invoke", json={"prompt": "Which large orders did Acme place?"},
                         headers={"Authorization": f"Bearer {RUNNER}"}), "agent invoke")
    offered = sorted(tool["function"]["name"] for tool in Fake.requests[0]["body"]["tools"])
    check({"search_around", "semantic_search"} <= set(offered) and "propose_action" not in offered,
          "an agent is offered the new read tools as it is the others", offered)
    check(run["answer"].startswith("Acme has two orders") and len(Fake.requests) == 2, "the agent answers", run)
    call_record = run["tool_calls"][0]
    check(call_record["tool"] == "search_around" and call_record["policy_decision"] == "ALLOWED"
          and sorted(row["id"] for row in call_record["output"]["rows"]) == ["ord-1", "ord-2"],
          "the agent's search_around ran as the caller", call_record)
    check({"type": "ontology_object", "id": "ord-1"} in run["citations"], "and its rows are citable", run["citations"])
    tool_reply = [m for m in Fake.requests[1]["body"]["messages"] if m["role"] == "tool"][0]
    check('"ord-1"' in tool_reply["content"] and not any(str(cost) in tool_reply["content"] for cost in COSTS),
          "the model read the linked orders, masked", tool_reply)
finally:
    os.environ["AUTH_MODE"] = "local"
    server.shutdown()

print(f"Richer agent tools verified: {passed} checks passed.")
