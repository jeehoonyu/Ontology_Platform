"""The generated TypeScript client compiles and runs (H2).

`POST /osdk/generate-client` returned, per object type, TypeScript declarations whose object
literal was not valid TypeScript and whose actions had no bodies. Now, for `language` typescript
(or both), it also returns `typescript_client`: one .ts file with no imports whose methods call
the app's own routes over the built-in `fetch`.

This test builds a small ontology in project alpha, with awkward and hostile names, and a type
and a function in beta that must not appear; generates the client with a project-scoped bearer
token; checks the file with `tsc --strict --noEmit` (target ES2020, lib es2020 + dom, then again
with stricter flags and, where @types/node is installed, against Node's own types); compiles it
with a driver whose `@ts-expect-error` lines prove the types reject wrong calls; and runs the
driver with node against the app served by uvicorn on 127.0.0.1 under AUTH_MODE=oidc, so every
call goes through the real middleware, token lookup and project scope.

The compile checks need the TypeScript compiler at frontend/node_modules/.bin/tsc (CI's backend
job runs `npm ci` there before the suite) and the run check needs `node` on PATH. When either is
missing those checks are skipped with a message saying so; the generation checks always run.

Run:
  python oms/test_typescript_client.py
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'typescript_client.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
TSC = REPO / "frontend" / "node_modules" / ".bin" / "tsc"
NODE_TYPES = REPO / "frontend" / "node_modules" / "@types" / "node"
NODE = shutil.which("node")

client = TestClient(app)
passed = 0
skipped = []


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
ok(client.post("/tenancy/organizations", json={"id": "ts-org", "display_name": "TS Org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "ts-org", "display_name": project}),
       f"project {project}", 201)

ok(client.post("/object-types", json={"id": "customer", "display_name": "Customer", "project_id": "alpha", "properties": {
    "name": {"type": "string", "required": True}, "tier": {"type": "string"}, "score": {"type": "integer"},
    "class": {"type": "string"}, "a-b": {"type": "string"}}}), "customer type")
ok(client.post("/object-types", json={"id": "order", "display_name": "Order", "project_id": "alpha", "properties": {
    "amount": {"type": "double"}, "status": {"type": "string"}}}), "order type")
# Awkward ids: a dash, a reserved word, a global the runtime uses, a leading digit.
ok(client.post("/object-types", json={"id": "order-line", "display_name": "Order line", "project_id": "alpha",
                                      "properties": {"unit-price": {"type": "number", "required": True},
                                                     "for": {"type": "integer"}, "9th": {"type": "boolean"}}}),
   "dashed type")
for awkward in ("class", "Promise", "9lives"):
    ok(client.post("/object-types", json={"id": awkward, "display_name": awkward, "project_id": "alpha",
                                          "properties": {"note": {"type": "string"}}}), f"type {awkward}")
ok(client.post("/object-types", json={"id": "beta_secret", "display_name": "Beta", "project_id": "beta",
                                      "properties": {"code": {"type": "string"}}}), "beta type")
ok(client.post("/link-types", json={"id": "placed", "display_name": "Placed", "project_id": "alpha",
                                    "source_object_type_id": "customer", "target_object_type_id": "order",
                                    "cardinality": "ONE_TO_MANY"}), "link type")
ok(client.post("/link-types", json={"id": "has-lines", "display_name": "Has lines", "project_id": "alpha",
                                    "source_object_type_id": "order", "target_object_type_id": "order-line",
                                    "cardinality": "ONE_TO_MANY"}), "dashed link type")
ok(client.post("/action-types", json={
    "id": "close_order", "display_name": "Close order", "project_id": "alpha",
    "parameters": {"order_id": {"type": "string", "required": True}, "reason": {"type": "string"}},
    "rules": {"object_mutations": [{"object_type_id": "order", "object_id": "$order_id", "set": {"status": "closed"}}]},
}), "action type")
ok(client.post("/action-types", json={
    "id": "refund-order", "display_name": "Refund order", "project_id": "alpha",
    "parameters": {"order_id": {"type": "string", "required": True}},
    "rules": {"requires_approval": True,
              "object_mutations": [{"object_type_id": "order", "object_id": "$order_id", "set": {"status": "refunded"}}]},
}), "approval action type")
ok(client.post("/ontology-functions", json={"id": "customer_count", "display_name": "Count", "kind": "compute",
                                            "object_type_id": "customer",
                                            "expression": {"type": "aggregate", "op": "count"}}), "function", 201)
ok(client.post("/ontology-functions", json={
    "id": "max-score", "display_name": "Max score", "kind": "compute", "object_type_id": "customer",
    "input_schema": {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]},
    "expression": {"type": "aggregate", "op": "max", "field": "score"}}), "typed function", 201)
ok(client.post("/ontology-functions", json={"id": "beta_fn", "display_name": "Beta fn", "kind": "compute",
                                            "object_type_id": "beta_secret",
                                            "expression": {"type": "aggregate", "op": "count"}}), "beta function", 201)

for i in range(7):
    ok(client.post("/objects", json={"id": f"cust-{i}", "project_id": "alpha", "object_type_id": "customer",
                                     "properties": {"name": f"Customer {i}", "tier": "gold" if i % 2 == 0 else "silver",
                                                    "score": i * 10, "class": "c", "a-b": "dash"}}), f"customer {i}")
for i, (amount, owner) in enumerate([(5.0, "cust-0"), (7.5, "cust-0"), (100.0, "cust-1")]):
    ok(client.post("/objects", json={"id": f"ord-{i}", "project_id": "alpha", "object_type_id": "order",
                                     "properties": {"amount": amount, "status": "open"}}), f"order {i}")
    ok(client.post("/links", json={"project_id": "alpha", "link_type_id": "placed",
                                   "source_object_id": owner, "target_object_id": f"ord-{i}"}), f"link {i}")
ok(client.post("/objects", json={"id": "line-1", "project_id": "alpha", "object_type_id": "order-line",
                                 "properties": {"unit-price": 2.5, "for": 3}}), "order line")
ok(client.post("/links", json={"project_id": "alpha", "link_type_id": "has-lines",
                               "source_object_id": "ord-0", "target_object_id": "line-1"}), "dashed link")

# --- an injection attempt: ids written to break out of a string, a comment or a template ----
EVIL_TYPE = 'evil"; globalThis.pwned = 1; //*/ `${globalThis.pwned = 2}` \u2028 \')'
EVIL_PROP = 'x"; globalThis.pwned = 3; //'
EVIL_ACTION = "act'); globalThis.pwned = 4; ('"
ok(client.post("/object-types", json={"id": EVIL_TYPE, "display_name": "Evil", "project_id": "alpha",
                                      "properties": {EVIL_PROP: {"type": "string"}, "123": {"type": "string"},
                                                     "constructor": {"type": "integer"}}}), "evil type")
ok(client.post("/action-types", json={"id": EVIL_ACTION, "display_name": "Evil action", "project_id": "alpha",
                                      "parameters": {"params": {"type": "string"}, "a-b": {"type": "string"},
                                                     EVIL_PROP: {"type": "string"}},
                                      "rules": {"object_mutations": []}}), "evil action")

# --- tokens: one that runs things in alpha, one that only reads it --------------------------
ok(client.post("/admin/service-accounts", json={"id": "ts-bot", "display_name": "TS bot", "organization_id": "ts-org"}),
   "service account", 201)
runner = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "ts-bot", "scopes": [
    "project:alpha:view", "project:alpha:edit", "project:alpha:execute"]}), "runner token", 201)["token"]
reader = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "ts-bot",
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


def tsc(*args, cwd):
    result = subprocess.run([str(TSC), *args], cwd=cwd, capture_output=True, text=True, timeout=300)
    return result.returncode, (result.stdout + result.stderr).strip()


# A driver that uses the client as a project would. Its `typeChecks` is never called: each
# line under `@ts-expect-error` must fail to compile, or tsc reports the directive as unused.
DRIVER = r'''
import { Client, ClientError, ObjectSet, OntologyObject, Customer, Order, OrderLine, CustomerProperties,
         CustomerObjectSet, ActionResult, FunctionResult } from "./ontology_client";

const ids = (objects: Array<{ objectId: string }>): string[] => objects.map((o) => o.objectId);

async function status(call: () => Promise<unknown>): Promise<unknown> {
  try {
    await call();
    return "no error";
  } catch (error) {
    return error instanceof ClientError ? { status: error.status, detail: error.detail, name: error.name }
                                        : String(error);
  }
}

export async function main(base: string, runner: string, reader: string, evilType: string): Promise<Record<string, unknown>> {
  const out: Record<string, unknown> = {};
  const api = new Client(base, runner, { projectId: "alpha" });
  const ro = new Client(base, reader);
  out["defaultProject"] = ro.projectId;

  const first = await ro.customer.fetchPage({ pageSize: 3 });
  const second = await ro.customer.fetchPage({ pageSize: 3, pageToken: first.nextPageToken });
  const third = await ro.customer.fetchPage({ pageSize: 3, pageToken: second.nextPageToken });
  out["pages"] = [first, second, third].map((p) => ({ ids: ids(p.data), next: p.nextPageToken, total: p.total }));
  const head: Customer | undefined = first.data[0];
  const name: string = head ? head.properties.name : "";
  out["firstName"] = name;
  out["firstScore"] = head ? head.properties.score : undefined;
  out["firstJson"] = JSON.parse(JSON.stringify(head));
  const iterated: string[] = [];
  for await (const customer of ro.customer.iterate(2)) {
    iterated.push(customer.objectId);
  }
  out["iterated"] = iterated;
  out["gold"] = ids((await ro.customer.where({ tier: "gold" }).fetchPage({ pageSize: 10 })).data).sort();
  out["high"] = ids((await ro.customer.where({ tier: "gold" }).where({ score: { gt: 20 } }).fetchPage()).data).sort();
  out["inList"] = ids((await ro.customer.where({ score: { in: [10, 30] } }).fetchPage()).data).sort();
  out["dashed"] = await ro.customer.where({ "a-b": "dash" }).aggregate("count");

  const one = await ro.customer.get("cust-3");
  out["one"] = { id: one.objectId, type: one.objectTypeId, project: one.projectId, tier: one.properties.tier,
                 cls: one.properties.class };
  out["missing"] = await status(() => ro.customer.get("nope"));

  out["count"] = await ro.customer.aggregate("count");
  out["silver"] = await ro.customer.where({ tier: "silver" }).aggregate("count");
  out["sum"] = await ro.customer.aggregate("sum", "score");
  out["max"] = await ro.customer.aggregate("max", "score");
  out["avg"] = await ro.order.aggregate("avg", "amount");

  const orders: Order[] = await (await ro.customer.get("cust-0")).links("placed");
  out["orders"] = ids(orders).sort();
  out["orderAmounts"] = orders.map((o) => o.properties.amount).sort();
  out["owners"] = ids(await (await ro.order.get("ord-2")).links("placed"));
  const lines: OrderLine[] = await (await ro.order.get("ord-0")).links("has-lines");
  out["lines"] = lines.map((l) => ({ id: l.objectId, price: l.properties["unit-price"], for: l.properties.for }));
  out["lineDirect"] = (await ro.order_line.get("line-1")).properties["unit-price"];

  const applied: ActionResult = await api.applyAction_close_order({ order_id: "ord-2" }, { idempotencyKey: "close-ord-2" });
  out["action"] = applied;
  out["actionAgain"] = await api.applyAction_close_order({ order_id: "ord-2" }, { idempotencyKey: "close-ord-2" });
  out["closed"] = (await ro.order.get("ord-2")).properties.status;
  out["openCount"] = await ro.order.where({ status: "open" }).aggregate("count");

  const pending = await api.applyAction_refund_order({ order_id: "ord-0" });
  out["approval"] = pending;
  out["approvalId"] = pending.requiresApproval ? pending.approval_request_id : null;
  out["afterApproval"] = (await ro.order.get("ord-0")).properties.status;

  out["forbidden"] = await status(() => ro.applyAction_close_order({ order_id: "ord-0" }));
  out["unchanged"] = (await ro.order.get("ord-0")).properties.status;
  out["beta"] = await status(() => api.objects("beta_secret").fetchPage());
  out["badToken"] = await status(() => new Client(base, "tok_wrong").customer.fetchPage());
  out["badOp"] = await status(() => ro.customer.aggregate("sum" as "count"));

  const counted: FunctionResult = await api.runFunction_customer_count();
  out["function"] = counted;
  out["typedFunction"] = await api.runFunction_max_score({ note: "highest" });
  out["functionRefused"] = await status(() => ro.runFunction_customer_count());

  const viaMap: CustomerObjectSet = api.objects("customer");
  out["viaMap"] = await viaMap.where({ tier: "gold" }).aggregate("count");
  const typedAsGeneric: ObjectSet = api.objects("order");
  const anyType: string = "order";
  const generic: ObjectSet = api.objects(anyType);
  out["generic"] = [await typedAsGeneric.where({ status: "closed" }).aggregate("count"),
                    await generic.where({ status: "closed", amount: { gte: 1 } }).aggregate("count")];
  const plain: OntologyObject = await ro.customer.get("cust-1");
  out["plain"] = plain.properties["tier"];
  out["awkward"] = {
    cls: await ro.class_.aggregate("count"), promise: await ro.Promise.aggregate("count"),
    lives: await ro.t_9lives.aggregate("count"), evil: await ro.objects(evilType).aggregate("count"),
  };
  out["objectTypes"] = (await ro.objectTypes()).map((t) => t["id"]).sort();
  out["pwned"] = (globalThis as { pwned?: unknown }).pwned ?? null;
  return out;
}

export function typeChecks(client: Client, props: CustomerProperties): void {
  // @ts-expect-error a required parameter is missing
  void client.applyAction_close_order({});
  // @ts-expect-error a parameter of the wrong type
  void client.applyAction_close_order({ order_id: 5 });
  // @ts-expect-error a parameter the action does not declare
  void client.applyAction_close_order({ order_id: "x", nope: 1 });
  // @ts-expect-error a property the type does not have
  void client.customer.where({ nope: 1 });
  // @ts-expect-error a filter value of the wrong type
  void client.customer.where({ score: "high" });
  // @ts-expect-error an operator the filter does not know
  void client.customer.where({ score: { between: [1, 2] } });
  // @ts-expect-error a link type the object does not have
  void client.order.get("x").then((o) => o.links("nope"));
  // @ts-expect-error an optional property may be null or absent
  const tier: string = props.tier;
  // @ts-expect-error sum needs a property of the type
  void client.customer.aggregate("sum", "nope");
  // @ts-expect-error sum needs a property
  void client.customer.aggregate("sum");
  // @ts-expect-error a required function input is missing
  void client.runFunction_max_score({});
  // @ts-expect-error beta's type is not in this client
  void client.beta_secret;
  // @ts-expect-error beta's function is not in this client
  void client.runFunction_beta_fn();
  // @ts-expect-error the constructor needs a token
  void new Client("http://localhost:8000");
  void tier;
}
'''

RUNNER = r'''
const { main } = require("./out/driver.js");
const [base, runner, reader, evil] = process.argv.slice(2);
main(base, runner, reader, Buffer.from(evil, "base64").toString("utf8")).then(
  (result) => { process.stdout.write(JSON.stringify(result)); },
  (error) => { console.error(error && error.stack ? error.stack : error); process.exit(1); });
'''

try:
    # --- generation, with the reader's token --------------------------------------------------
    status, generated = post("/api/v1/osdk/generate-client", {"language": "typescript", "project_id": "alpha"}, reader)
    check(status == 200, "a read-only project token generates the TypeScript client", generated)
    source = generated["typescript_client"]
    check(generated["typescript_client_filename"] == "ontology_client.ts" and generated["project_id"] == "alpha",
          "the response names the file and the project",
          {k: generated.get(k) for k in ("typescript_client_filename", "project_id")})
    check("python_client" not in generated, "typescript alone carries no python file", sorted(generated))
    check({o["object_type_id"] for o in generated["sdk"]} ==
          {"customer", "order", "order-line", "class", "Promise", "9lives", EVIL_TYPE},
          "the client covers alpha's types alone", [o["object_type_id"] for o in generated["sdk"]])
    check("beta_secret" not in source and "beta_fn" not in source and "beta" not in source.replace("alpha", ""),
          "nothing of beta's types or functions is in the file")
    check(not any(line.lstrip().startswith(("import ", "import{", "require(")) for line in source.splitlines())
          and "require(" not in source, "the file imports nothing")
    check('export const DEFAULT_PROJECT_ID: string | null = "alpha";' in source, "the project is the default")
    for needle in ("class Client extends ClientBase", "get customer(): CustomerObjectSet",
                   "get order_line(): OrderLineObjectSet", "get class_(): ClassObjectSet",
                   "get Promise(): Promise_2ObjectSet", "get t_9lives(): T9livesObjectSet",
                   '"name": string;', '"tier"?: string | null;', '"a-b"?: string | null;', '"unit-price": number;',
                   '"placed": Order;', '"has-lines": OrderLine;', '"order_id": string;', '"reason"?: string;',
                   "applyAction_close_order(params: CloseOrderParams,", "applyAction_refund_order(params: RefundOrderParams,",
                   "runFunction_customer_count(inputs: Record<string, unknown> = {})",
                   "runFunction_max_score(inputs: MaxScoreInputs)", '"note": string;'):
        check(needle in source, f"the file declares {needle}")
    # Every hostile id reaches the file as a JSON string literal and nowhere else.
    literals = [json.dumps(hostile, ensure_ascii=True) for hostile in (EVIL_TYPE, EVIL_PROP, EVIL_ACTION)]
    check(all(literal in source for literal in literals), "the crafted ids survive as data", literals)
    stripped = source
    for literal in literals:
        stripped = stripped.replace(literal, '""')
    check("globalThis.pwned" in source and "globalThis.pwned" not in stripped,
          "the injected text appears only inside those string literals")
    check("\u2028" not in source and all(ord(ch) < 128 for ch in source), "the file is ASCII only")

    # --- the request stays compatible -----------------------------------------------------------
    status, both = post("/api/v1/osdk/generate-client", {}, reader)
    check(status == 200 and {"python_client", "typescript_client", "sdk", "actions", "functions", "preamble_ts"} <= set(both)
          and "typescript" in both["sdk"][0] and "python" in both["sdk"][0],
          "the default answers both clients beside the old descriptors", sorted(both))
    status, py_only = post("/api/v1/osdk/generate-client", {"language": "python"}, reader)
    check(status == 200 and "typescript_client" not in py_only and "python_client" in py_only,
          "python alone carries no TypeScript file", sorted(py_only))
    status, refused = post("/api/v1/osdk/generate-client", {"language": "typescript", "project_id": "beta"}, reader)
    check(status == 403, "a token for alpha cannot generate beta's client", refused)

    work = Path(tmpdir.name) / "ts"
    work.mkdir()
    (work / "ontology_client.ts").write_text(source, encoding="utf-8")
    (work / "driver.ts").write_text(DRIVER, encoding="utf-8")
    (work / "run.cjs").write_text(RUNNER, encoding="utf-8")

    if not TSC.exists():
        skipped.append(f"compile and run checks: no TypeScript compiler at {TSC} (run `npm ci` in frontend/)")
    else:
        # --- it compiles, strictly ------------------------------------------------------------
        code, output = tsc("--strict", "--noEmit", "--target", "ES2020", "--lib", "es2020,dom",
                           "ontology_client.ts", cwd=work)
        check(code == 0, "tsc --strict --noEmit (ES2020, lib dom) accepts the client", output)
        code, output = tsc("--strict", "--noEmit", "--target", "ES2020", "--lib", "es2020,dom",
                           "--noUnusedLocals", "--noUnusedParameters", "--noImplicitReturns", "--noImplicitOverride",
                           "--exactOptionalPropertyTypes", "--noUncheckedIndexedAccess",
                           "--noPropertyAccessFromIndexSignature", "--isolatedModules",
                           "ontology_client.ts", cwd=work)
        check(code == 0, "and with the stricter flags a project may use", output)
        if NODE_TYPES.exists():
            code, output = tsc("--strict", "--noEmit", "--target", "ES2020", "--lib", "es2020", "--moduleResolution",
                               "node", "--typeRoots", str(NODE_TYPES.parent), "--types", "node",
                               "ontology_client.ts", cwd=work)
            check(code == 0, "and against Node's own types, without the DOM library", output)
        else:
            skipped.append(f"the Node-types compile: no @types/node at {NODE_TYPES}")
        code, output = tsc("--strict", "--target", "ES2020", "--lib", "es2020,dom", "--module", "commonjs",
                           "--outDir", "out", "ontology_client.ts", "driver.ts", cwd=work)
        check(code == 0, "the driver compiles, and every @ts-expect-error line is a type error", output)

        # A wrong call is caught at compile time: the same driver with one expectation removed fails.
        broken = DRIVER.replace("  // @ts-expect-error a parameter of the wrong type\n", "", 1)
        (work / "broken.ts").write_text(broken, encoding="utf-8")
        code, output = tsc("--strict", "--noEmit", "--target", "ES2020", "--lib", "es2020,dom", "broken.ts", cwd=work)
        check(code != 0 and "TS2322" in output and "'number' is not assignable to type 'string'" in output,
              "a parameter of the wrong type does not compile", output)

        if not NODE:
            skipped.append("the run check: no node on PATH")
        else:
            # --- it runs, against the real server ----------------------------------------------
            import base64
            env = {**os.environ, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
            run = subprocess.run([NODE, "run.cjs", BASE, runner, reader,
                                  base64.b64encode(EVIL_TYPE.encode()).decode()],
                                 cwd=work, capture_output=True, text=True, timeout=180, env=env)
            check(run.returncode == 0, "node runs the compiled client", run.stderr[-3000:])
            out = json.loads(run.stdout)
            seen = [f"cust-{i}" for i in range(7)]

            check(out["defaultProject"] == "alpha", "the default project is the generated one", out["defaultProject"])
            pages = out["pages"]
            check([p["ids"] for p in pages] == [seen[0:3], seen[3:6], seen[6:7]] and pages[0]["total"] == 7
                  and pages[0]["next"] and pages[2]["next"] is None,
                  "three pages walk every customer once and the last has no token", pages)
            check(out["firstName"] == "Customer 0" and out["firstScore"] == 0, "properties come back typed", out)
            check(out["firstJson"] == {"id": "cust-0", "object_type_id": "customer", "project_id": "alpha",
                                       "properties": {"name": "Customer 0", "tier": "gold", "score": 0, "class": "c",
                                                      "a-b": "dash"}},
                  "an object serialises to its row, without the client", out["firstJson"])
            check(out["iterated"] == seen, "iterate pages through the same set", out["iterated"])
            check(out["gold"] == ["cust-0", "cust-2", "cust-4", "cust-6"], "where filters by equality", out["gold"])
            check(out["high"] == ["cust-4", "cust-6"], "where chains and takes operators", out["high"])
            check(out["inList"] == ["cust-1", "cust-3"], "the in operator", out["inList"])
            check(out["dashed"] == 7, "a dashed property filters under its own name", out["dashed"])
            check(out["one"] == {"id": "cust-3", "type": "customer", "project": "alpha", "tier": "silver", "cls": "c"},
                  "get returns one typed object", out["one"])
            check(isinstance(out["missing"], dict) and out["missing"]["status"] == 404
                  and out["missing"]["name"] == "ClientError", "a missing object throws ClientError(404)", out["missing"])

            check(out["count"] == 7 and out["silver"] == 3, "count, and count of a filtered set", out)
            check(out["sum"] == 210 and out["max"] == 60, "sum and max", (out["sum"], out["max"]))
            check(abs(out["avg"] - (5.0 + 7.5 + 100.0) / 3) < 1e-9, "avg", out["avg"])

            check(out["orders"] == ["ord-0", "ord-1"] and out["orderAmounts"] == [5, 7.5], "a customer's orders",
                  out["orders"])
            check(out["owners"] == ["cust-1"], "the link walked from the other end", out["owners"])
            check(out["lines"] == [{"id": "line-1", "price": 2.5, "for": 3}] and out["lineDirect"] == 2.5,
                  "a dashed link and dashed property", out["lines"])

            action = out["action"]
            check(action["status"] == "SUCCESS" and action["requiresApproval"] is False
                  and "ord-2" in action["mutated_object_ids"], "the action runs and returns the server's result", action)
            check(out["actionAgain"]["status"] == "SUCCESS_CACHED", "the idempotency key is sent", out["actionAgain"])
            check(out["closed"] == "closed" and out["openCount"] == 2, "and changed the data", out)
            approval = out["approval"]
            check(approval["status"] == "REQUIRES_APPROVAL" and approval["requiresApproval"] is True
                  and out["approvalId"] and approval["approval_request_id"] == out["approvalId"],
                  "an action that needs approval says so, with its request id", approval)
            check(out["afterApproval"] == "open", "and changed nothing", out["afterApproval"])

            forbidden = out["forbidden"]
            check(isinstance(forbidden, dict) and forbidden["status"] == 403 and "execute" in str(forbidden["detail"]),
                  "a read-only token's action throws ClientError(403) with the server's message", forbidden)
            check(out["unchanged"] == "open", "and nothing changed", out["unchanged"])
            check(isinstance(out["beta"], dict) and out["beta"]["status"] in (403, 404),
                  "reading another project's type is refused", out["beta"])
            check(isinstance(out["badToken"], dict) and out["badToken"]["status"] == 401, "a bad token is 401",
                  out["badToken"])
            check(out["badOp"] == "Error: sum needs a property", "a malformed aggregate is refused before a call",
                  out["badOp"])

            check(out["function"].get("output") == 7, "the ontology function runs and returns its output",
                  out["function"])
            check(out["typedFunction"].get("output") == 60, "a function with typed inputs runs", out["typedFunction"])
            check(isinstance(out["functionRefused"], dict) and out["functionRefused"]["status"] == 403,
                  "a read-only token cannot run a function", out["functionRefused"])
            check(out["viaMap"] == 4 and out["generic"] == [1, 1] and out["plain"] == "silver", "objects(id) returns the typed set and a generic one",
                  (out["viaMap"], out["generic"]))
            check(out["awkward"] == {"cls": 0, "promise": 0, "lives": 0, "evil": 0},
                  "awkward and hostile ids reach the server byte for byte", out["awkward"])
            check(out["objectTypes"] == sorted(["customer", "order", "order-line", "class", "Promise", "9lives", EVIL_TYPE]),
                  "objectTypes lists the project's types", out["objectTypes"])
            check(out["pwned"] is None, "loading and running the client ran no injected code", out["pwned"])
finally:
    os.environ["AUTH_MODE"] = "local"
    server.should_exit = True
    thread.join(timeout=10)

for reason in skipped:
    print(f"SKIPPED {reason}")
print(f"Generated TypeScript client verified: {passed} checks passed"
      + (f", {len(skipped)} check group(s) skipped." if skipped else "."))
