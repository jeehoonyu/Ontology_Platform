"""The generated Python client runs (A6 of PLAN_AIP_ROUND_2026-12-25).

`POST /osdk/generate-client` used to return Python whose methods were `...`. Now it returns one
file, standard library only, whose object sets, links, actions and functions call the app's own
routes. This test builds a small ontology in project alpha (and a type in beta it must not see),
generates the client with a project-scoped bearer token, writes it to a temp file, imports it,
and runs it against the app served by uvicorn on 127.0.0.1 under AUTH_MODE=oidc, so each call
goes through the real middleware, token lookup and project scope.

Run:
  python oms/test_python_client.py
"""
import importlib.util
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'python_client.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    success = response.status_code == expect or (expect == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# --- the fixture ontology, built in local mode ---------------------------------------------
ok(client.post("/tenancy/organizations", json={"id": "sdk-org", "display_name": "SDK Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "sdk-org", "display_name": project}),
       f"project {project}", 201)

ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "tier": {"type": "string"}, "score": {"type": "integer"},
    "class": {"type": "string"}, "links": {"type": "string"}}}), "customer type")
ok(client.post("/object-types", json={"id": "order", "display_name": "Order", "project_id": "alpha", "properties": {
    "amount": {"type": "double"}, "status": {"type": "string"}}}), "order type")
ok(client.post("/object-types", json={"id": "beta_secret", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")
ok(client.post("/link-types", json={"id": "placed", "display_name": "Placed", "project_id": "alpha",
                                    "source_object_type_id": "customer", "target_object_type_id": "order",
                                    "cardinality": "ONE_TO_MANY"}), "link type")
ok(client.post("/action-types", json={
    "id": "close_order", "display_name": "Close order", "project_id": "alpha",
    "parameters": {"order_id": {"type": "string", "required": True}},
    "rules": {"object_mutations": [{"object_type_id": "order", "object_id": "$order_id", "set": {"status": "closed"}}]},
}), "action type")
ok(client.post("/ontology-functions", json={"id": "customer_count", "display_name": "Count", "kind": "compute",
                                            "object_type_id": "customer",
                                            "expression": {"type": "aggregate", "op": "count"}}), "function", 201)

for i in range(7):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer",
                                     "properties": {"name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver",
                                                    "score": i * 10, "class": "c", "links": "l"}}), f"customer {i}")
for i, (amount, owner) in enumerate([(5.0, "cust-0"), (7.5, "cust-0"), (100.0, "cust-1")]):
    ok(client.post("/objects", json={"id": f"ord-{i}", "project_id": "alpha", "object_type_id": "order",
                                     "properties": {"amount": amount, "status": "open"}}), f"order {i}")
    ok(client.post("/links", json={"project_id": "alpha", "link_type_id": "placed",
                                   "source_object_id": owner, "target_object_id": f"ord-{i}"}), f"link {i}")

# --- an injection attempt: ids written to break out of a string or a docstring -------------
EVIL_TYPE = 'evil"""\nimport os; os.system("echo pwned")  # \'); raise SystemExit(\''
EVIL_PROP = 'x = __import__("os").system("echo pwned") #'
EVIL_ACTION = "act'; raise SystemExit('x"
ok(client.post("/object-types", json={"id": EVIL_TYPE, "display_name": "Evil", "project_id": "alpha",
                                      "properties": {EVIL_PROP: {"type": "string"}, "123": {"type": "string"},
                                                     "for": {"type": "integer"}}}), "evil type")
ok(client.post("/action-types", json={"id": EVIL_ACTION, "display_name": "Evil action", "project_id": "alpha",
                                      "parameters": {"self": {"type": "string"}, "a-b": {"type": "string"}},
                                      "rules": {"object_mutations": []}}), "evil action")

# --- tokens: one that runs things in alpha, one that only reads it --------------------------
ok(client.post("/admin/service-accounts", json={"id": "sdk-bot", "display_name": "SDK bot", "organization_id": "sdk-org"}),
   "service account", 201)
runner = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "sdk-bot", "scopes": [
    "project:alpha:view", "project:alpha:edit", "project:alpha:execute"]}), "runner token", 201)["token"]
reader = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "sdk-bot",
                                               "scopes": ["project:alpha:view"]}), "reader token", 201)["token"]


# --- serve the app on a free local port ----------------------------------------------------
def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


port = free_port()
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
check(server.started, "uvicorn started on 127.0.0.1")
BASE = f"http://127.0.0.1:{port}"
os.environ["AUTH_MODE"] = "oidc"


def post(path, body, token):
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"null")


try:
    # --- generation, with the reader's token --------------------------------------------------
    status, generated = post("/api/v1/osdk/generate-client", {"language": "python", "project_id": "alpha"}, reader)
    check(status == 200, "a read-only project token generates the client", generated)
    source = generated["python_client"]
    check(generated["project_id"] == "alpha" and generated["python_client_filename"] == "ontology_client.py",
          "the response names the project and the file", {k: generated[k] for k in ("project_id", "python_client_filename")})
    check({o["object_type_id"] for o in generated["sdk"]} == {"customer", "order", EVIL_TYPE},
          "the client covers alpha's types alone", [o["object_type_id"] for o in generated["sdk"]])
    check("beta_secret" not in source and "beta" not in source.replace("alpha", ""), "nothing of beta in the file")
    check(" ...\n" not in source and ": ...\n" not in source, "no stub methods are left")
    compile(source, "ontology_client.py", "exec")
    check(True, "the client is valid Python")
    status, refused = post("/api/v1/osdk/generate-client", {"language": "python", "project_id": "beta"}, reader)
    check(status == 403, "a token for alpha cannot generate beta's client", refused)

    imports = {line.split()[1] for line in source.splitlines() if line.startswith(("import ", "from "))}
    check(imports <= {"__future__", "json", "urllib.error", "urllib.parse", "urllib.request", "uuid", "dataclasses",
                      "typing"}, "standard library only", imports)

    path = os.path.join(tmpdir.name, "ontology_client.py")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(source)
    spec = importlib.util.spec_from_file_location("ontology_client", path)
    sdk = importlib.util.module_from_spec(spec)
    sys.modules["ontology_client"] = sdk
    spec.loader.exec_module(sdk)
    check(not os.path.exists(os.path.join(os.getcwd(), "pwned")), "importing ran no injected code")

    # --- the injected ids are harmless names and literals --------------------------------------
    evil_cls = sdk._TYPES[EVIL_TYPE]
    check(evil_cls._type_id == EVIL_TYPE, "the crafted type id survives as data, byte for byte", evil_cls._type_id)
    check(all(attr.isidentifier() for attr in evil_cls._fields), "its property names became identifiers",
          evil_cls._fields)
    check(set(evil_cls._fields.values()) == {EVIL_PROP, "123", "for"}, "mapped back to the original names",
          evil_cls._fields)
    check("for_" in evil_cls._fields and "p_123" in evil_cls._fields, "keywords and leading digits are renamed",
          evil_cls._fields)
    evil_methods = [name for name in dir(sdk.Client) if name.startswith("apply_action_act")]
    check(len(evil_methods) == 1 and evil_methods[0].isidentifier(), "the crafted action is one plain method",
          evil_methods)
    check("import os" not in "".join(line for line in source.splitlines() if not line.strip().startswith(("_type_id",
          "_fields", "_TYPES", "_SETS", "_LINKS", "return self._apply_action"))),
          "the injected text appears only inside string literals")
    customer_cls = sdk._TYPES["customer"]
    check(customer_cls._fields.get("class_") == "class" and customer_cls._fields.get("links_") == "links",
          "a property named like a keyword or a method is renamed, not lost", customer_cls._fields)

    api = sdk.Client(BASE, runner, "alpha")
    read_only = sdk.Client(BASE, reader, "alpha")

    # --- where + fetch_page with real paging ----------------------------------------------------
    first = read_only.customer.fetch_page(page_size=3)
    check(len(first) == 3 and first.total == 7 and first.next_page_token, "the first page", (len(first), first.total))
    check(isinstance(first[0], sdk._TYPES["customer"]) and first[0].name == "Customer 0" and first[0].score == 0,
          "objects come back as the typed dataclass", first[0])
    second = read_only.customer.fetch_page(page_size=3, page_token=first.next_page_token)
    third = read_only.customer.fetch_page(3, second.next_page_token)
    seen = [o.object_id for o in list(first) + list(second) + list(third)]
    check(seen == [f"cust-{i}" for i in range(7)] and third.next_page_token is None,
          "three pages walk every customer once and the last has no token", seen)
    check([o.object_id for o in read_only.customer.iterate(page_size=2)] == seen, "iterate pages through the same set")
    gold = read_only.customer.where(tier="gold").fetch_page(page_size=10)
    check(sorted(o.object_id for o in gold) == ["cust-0", "cust-2", "cust-4", "cust-6"], "where filters by equality",
          [o.object_id for o in gold])
    high = read_only.customer.where(tier="gold").where(score={"gt": 20}).fetch_page()
    check(sorted(o.object_id for o in high) == ["cust-4", "cust-6"], "where chains and takes operators",
          [o.object_id for o in high])

    # --- get ------------------------------------------------------------------------------------
    one = read_only.customer.get("cust-3")
    check(one.object_id == "cust-3" and one.tier == "silver" and one.class_ == "c", "get returns one typed object", one)
    try:
        read_only.customer.get("nope")
        check(False, "a missing object raises")
    except sdk.ClientError as exc:
        check(exc.status == 404, "a missing object raises ClientError(404)", exc.status)

    # --- aggregate ------------------------------------------------------------------------------
    check(read_only.customer.aggregate("count") == 7, "count")
    check(read_only.customer.where(tier="silver").aggregate("count") == 3, "count of a filtered set")
    check(read_only.customer.aggregate("sum", "score") == 210, "sum", read_only.customer.aggregate("sum", "score"))
    check(read_only.customer.aggregate("max", "score") == 60, "max")
    check(read_only.order.aggregate("avg", "amount") == (5.0 + 7.5 + 100.0) / 3, "avg")

    # --- links ----------------------------------------------------------------------------------
    orders = read_only.customer.get("cust-0").links("placed")
    check(sorted(o.object_id for o in orders) == ["ord-0", "ord-1"] and all(isinstance(o, sdk._TYPES["order"]) for o in orders),
          "a customer's orders, typed", [o.object_id for o in orders])
    owners = read_only.order.get("ord-2").links("placed")
    check([o.object_id for o in owners] == ["cust-1"], "the link walked from the other end", [o.object_id for o in owners])

    # --- actions --------------------------------------------------------------------------------
    result = api.apply_action_close_order(order_id="ord-2")
    check(result["status"] == "SUCCESS" and "ord-2" in result["mutated_object_ids"], "the action runs", result)
    check(read_only.order.get("ord-2").status == "closed", "and changed the data")
    check(read_only.order.where(status="open").aggregate("count") == 2, "the change is visible to queries")

    # --- a forbidden call -----------------------------------------------------------------------
    try:
        read_only.apply_action_close_order(order_id="ord-0")
        check(False, "a read-only token cannot run an action")
    except sdk.ClientError as exc:
        check(exc.status == 403 and "execute" in str(exc.detail), "a read-only token's action is ClientError(403)",
              (exc.status, exc.detail))
    check(read_only.order.get("ord-0").status == "open", "and nothing changed")
    try:
        sdk.Client(BASE, runner).objects("beta_secret").fetch_page()
        check(False, "alpha's token cannot read beta")
    except sdk.ClientError as exc:
        check(exc.status in (403, 404), "reading another project's type is refused", exc.status)
    try:
        sdk.Client(BASE, "tok_wrong").customer.fetch_page()
        check(False, "a bad token is refused")
    except sdk.ClientError as exc:
        check(exc.status == 401, "a bad token is ClientError(401)", exc.status)

    # --- functions ------------------------------------------------------------------------------
    output = api.run_function_customer_count()
    check(isinstance(output, dict) and output, "the ontology function runs and returns its output", output)

    # --- the request stays compatible -----------------------------------------------------------
    status, both = post("/api/v1/osdk/generate-client", {}, reader)
    check(status == 200 and "python_client" in both and "typescript" in both["sdk"][0], "the default still answers both",
          sorted(both))
    status, ts_only = post("/api/v1/osdk/generate-client", {"language": "typescript"}, reader)
    check(status == 200 and "python_client" not in ts_only, "typescript alone carries no python file", sorted(ts_only))
finally:
    os.environ["AUTH_MODE"] = "local"
    server.should_exit = True
    thread.join(timeout=10)

print(f"Generated Python client verified: {passed} checks passed.")
