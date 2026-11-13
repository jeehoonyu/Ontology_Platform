"""R16 of GOAL_REPAIR, step 5: what agents, logic, MCP and the model gateway read is masked too.

An agent reads objects for the person who invokes it, and so does a logic function, an MCP tool
and the model gateway; none of them asked whether that person may read a masked property. A
viewer read the salary from an agent's context pack, an operator from what an agent's tool
returned, and anyone from what a cleared caller's run had stored. Each is driven here as a
viewer, an operator without `view_sensitive`, a cleared caller and the local administrator.
"""

import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_agents.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.production_auth import Principal, current_principal  # noqa: E402


client = TestClient(app)
passed = 0
MASK = "***"


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def ok(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


def principal(name, *permissions):
    return Principal(id=name, display_name=name, email=None, roles=["viewer"],
                     permissions=list(permissions), project_ids=["default"])


VIEWER = principal("viewer", "view")
OPERATOR = principal("operator", "view", "edit", "execute")
CLEARED = principal("cleared", "view", "edit", "execute", "view_sensitive")


def as_caller(who, method, path, **kwargs):
    app.dependency_overrides[current_principal] = lambda: who
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(current_principal, None)


RAW = ["91000", "52000", "70500", "111-22-3333", "111-22-3334", "777-88-9999"]


def no_raw(payload, label):
    text = json.dumps(payload, default=str)
    leaked = [value for value in RAW if value in text]
    check(not leaked, f"{label} carried {leaked}")


def refused(response, label, fields):
    detail = ok(response, label, expected=403)["detail"]
    check(detail["fields"] == fields, f"{label}: refused for {detail['fields']}, expected {fields}")
    no_raw(detail, label)


# --- seed, as the local administrator ---------------------------------------------------
ok(client.post("/object-types", json={
    "id": "probe_person", "project_id": "default", "display_name": "Probe person", "description": "masking probe",
    "properties": {"name": {"type": "string"}},
}), "create probe_person")
ok(client.put("/ontology/object-types/probe_person/profile", json={
    "api_name": "ProbePerson", "primary_key": "personId", "title_key": "name", "properties": {
        "personId": {"base_type": "string", "required": True},
        "name": {"base_type": "string"},
        "team": {"base_type": "string"},
        "salary": {"base_type": "double", "sensitive": True},
        "ssn": {"base_type": "string", "sensitive": True},
    },
}), "profile")
for object_id, name, salary, ssn in (("p1", "Ada Lovelace", 91000, "111-22-3333"),
                                     ("p2", "Ada Lovelace", 52000, "111-22-3334"),
                                     ("p3", "Cy Young", 70500, "777-88-9999")):
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "team": "core", "salary": salary, "ssn": ssn},
    }), f"create {object_id}")
# A duplicate pair, matched on the SSN among other fields, so Explain quotes both SSNs.
ok(client.post("/entity-resolution/jobs", json={
    "project_id": "default", "object_type_id": "probe_person", "fields": ["name", "ssn"], "threshold": 70,
}), "entity resolution job")
ok(client.post("/agents", json={
    "id": "probe_agent", "project_id": "default", "display_name": "Probe agent",
    "allowed_object_types": ["probe_person"], "allowed_actions": [], "approval_required": True,
}), "create probe_agent")


def person(objects, object_id):
    return next(obj for obj in objects if obj["id"] == object_id)


# --- 5a: the context pack, a session, an eval run ----------------------------------------
pack = ok(as_caller(VIEWER, "get", "/agents/probe_agent/context"), "a viewer's context")
objects = pack["packs"][0]["objects"]
check(len(objects) == 3, f"the pack holds {len(objects)} objects")
check(all(obj["properties"]["salary"] == MASK and obj["properties"]["ssn"] == MASK for obj in objects), objects)
check(person(objects, "p3")["properties"]["name"] == "Cy Young", "an open property was masked")
no_raw(pack, "a viewer's context")
cleared_pack = ok(as_caller(CLEARED, "get", "/agents/probe_agent/context"), "a cleared caller's context")
check(person(cleared_pack["packs"][0]["objects"], "p1")["properties"]["salary"] == 91000, "a cleared caller reads the salary")
check(person(ok(client.get("/agents/probe_agent/context"), "the administrator's context")["packs"][0]["objects"], "p2")
      ["properties"]["ssn"] == "111-22-3334", "the administrator reads the SSN")

session = ok(as_caller(OPERATOR, "post", "/agents/probe_agent/sessions",
                       json={"user_prompt": "who is on the team", "max_context_objects": 5}), "an operator's session")
check(all(obj["properties"]["salary"] == MASK for obj in session["context"]["packs"][0]["objects"]), session["context"])
warnings = session["context"]["decision_intelligence"]["duplicate_warnings"]
check(warnings, "the session's decision context names the duplicate pair")
for warning in warnings:
    reasons = {reason["field"]: reason for reason in warning["reasons"]}
    check(reasons["ssn"]["left"] == MASK and reasons["ssn"]["right"] == MASK, f"a duplicate quoted the SSNs: {reasons}")
    check(reasons["name"]["left"] == "Ada Lovelace", f"an open reason was masked: {reasons}")
no_raw(session, "an operator's session")
cleared_session = ok(as_caller(CLEARED, "post", "/agents/probe_agent/sessions",
                               json={"user_prompt": "who is on the team"}), "a cleared caller's session")
check({reason["field"]: reason for reason in cleared_session["context"]["decision_intelligence"]["duplicate_warnings"][0]
       ["reasons"]}["ssn"]["left"] in {"111-22-3333", "111-22-3334"}, "a cleared caller's duplicate quotes the SSN")

# A filter on a masked property answers it by which objects it keeps.
for path, body in (("/agents/probe_agent/sessions", {"user_prompt": "x", "filters": {"probe_person": {"ssn": "111-22-3333"}}}),):
    refused(as_caller(OPERATOR, "post", path, json=body), "an operator's session filtered by the SSN", ["ssn"])
narrowed = ok(as_caller(OPERATOR, "post", "/agents/probe_agent/sessions",
                        json={"user_prompt": "x", "filters": {"probe_person": {"name": "Cy Young"}}}), "an open filter")
check([obj["id"] for obj in narrowed["context"]["packs"][0]["objects"]] == ["p3"], narrowed["context"]["packs"])
check(len(ok(as_caller(CLEARED, "post", "/agents/probe_agent/sessions", json={
    "user_prompt": "x", "filters": {"probe_person": {"ssn": "111-22-3333"}}}), "a cleared filter")
    ["context"]["packs"][0]["objects"]) == 1, "a cleared caller filters by the SSN")

ok(client.post("/eval-suites", json={
    "id": "probe-suite", "project_id": "default", "display_name": "Probe suite", "target_agent_id": "probe_agent",
    "cases": [{"id": "c1", "prompt": "who", "expected_context_object_types": ["probe_person"]}],
}), "an eval suite")
ok(client.post("/eval-suites", json={
    "id": "probe-suite-ssn", "project_id": "default", "display_name": "Probe suite by SSN", "target_agent_id": "probe_agent",
    "cases": [{"id": "c1", "prompt": "who", "filters": {"probe_person": {"ssn": "111-22-3333"}},
               "expected_context_object_types": ["probe_person"]}],
}), "an eval suite filtered by the SSN")
run = ok(as_caller(OPERATOR, "post", "/eval-suites/probe-suite/run"), "an operator's eval run")
check(run["score"] == 100, run)
refused(as_caller(OPERATOR, "post", "/eval-suites/probe-suite-ssn/run"), "an operator's eval run filtered by the SSN", ["ssn"])
check(ok(as_caller(CLEARED, "post", "/eval-suites/probe-suite-ssn/run"), "a cleared eval run")["score"] == 100,
      "a cleared caller's eval run filters by the SSN")

# --- 5b: an agent's tools, retrieval, workers and stored runs -----------------------------
from app import aip_agents, platform_runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402

ok(client.post("/ontology-functions", json={"id": "top_pay", "display_name": "Top pay", "kind": "compute",
    "object_type_id": "probe_person", "expression": {"type": "aggregate", "op": "max", "field": "salary"}}), "max salary", expected=201)
ok(client.post("/ontology-functions", json={"id": "headcount", "display_name": "Headcount", "kind": "compute",
    "object_type_id": "probe_person", "expression": {"type": "aggregate", "op": "count", "field": "salary"}}), "headcount", expected=201)
ok(client.put("/aip/agents/probe_agent/tools", json={"tools": [
    {"name": "people", "type": "object_query", "object_type_id": "probe_person", "trigger": "people"},
    {"name": "by_ssn", "type": "object_query", "object_type_id": "probe_person", "filters": {"ssn": "111-22-3333"},
     "trigger": "ssnlookup"},
    {"name": "by_team", "type": "object_query", "object_type_id": "probe_person", "filters": {"team": "core"},
     "trigger": "teamlookup"},
    {"name": "top_pay", "type": "function", "function_id": "top_pay", "trigger": "toppay"},
    {"name": "headcount", "type": "function", "function_id": "headcount", "trigger": "headcount"},
], "retrieval": {"ontology": ["probe_person"]}}), "configure the tools")


def call(run, name):
    return next(item for item in run["tool_calls"] if item["tool"] == name)


inv = ok(as_caller(OPERATOR, "post", "/aip/agents/probe_agent/invoke",
                   json={"prompt": "people toppay headcount teamlookup ssnlookup"}), "an operator's invocation")
people = call(inv, "people")["output"]
check(people["count"] == 3 and all(row["properties"]["salary"] == MASK and row["properties"]["ssn"] == MASK
                                   for row in people["rows"]), people)
check(person(people["rows"], "p3")["properties"]["name"] == "Cy Young", "an open property was masked in a tool's rows")
check(call(inv, "by_team")["output"]["count"] == 3, "a filter on an open property still runs")
by_ssn = call(inv, "by_ssn")
check(by_ssn["policy_decision"] == "DENIED" and by_ssn["output"]["masked_fields"] == ["ssn"] and "rows" not in by_ssn["output"],
      f"a tool filtering by the SSN: {by_ssn}")
top = call(inv, "top_pay")
check(top["policy_decision"] == "DENIED" and top["output"]["masked_fields"] == ["salary"] and "output" not in top["output"],
      f"a function taking the top salary: {top}")
headcount = call(inv, "headcount")
check(headcount["policy_decision"] == "ALLOWED" and headcount["output"]["output"] == 3, f"a count reads no value: {headcount}")
check(inv["policy_summary"]["denied_tools"] == 2 and inv["policy_summary"]["decision"] == "DENIED", inv["policy_summary"])
check(all(obj["properties"]["salary"] == MASK for obj in inv["retrieval"]["ontology_packs"][0]["objects"]), inv["retrieval"])
no_raw(inv, "an operator's invocation")

cleared_inv = ok(as_caller(CLEARED, "post", "/aip/agents/probe_agent/invoke", json={"prompt": "people toppay ssnlookup"}),
                 "a cleared caller's invocation")
check(call(cleared_inv, "top_pay")["output"]["output"] == 91000, "a cleared caller reads the top salary")
check(call(cleared_inv, "by_ssn")["output"]["count"] == 1, "a cleared caller filters by the SSN")
check(person(call(cleared_inv, "people")["output"]["rows"], "p1")["properties"]["salary"] == 91000, "cleared rows")
check(person(cleared_inv["retrieval"]["ontology_packs"][0]["objects"], "p1")["properties"]["ssn"] == "111-22-3333", "cleared retrieval")

# What a cleared caller's run stored is masked again for whoever reads it.
runs = ok(as_caller(VIEWER, "get", "/aip/agents/probe_agent/runs"), "a viewer reading the stored runs")
check(len(runs) == 2, f"{len(runs)} runs")
no_raw(runs, "a viewer reading the stored runs")
stored = next(run for run in runs if run["run_id"] == cleared_inv["run_id"])
check(call(stored, "top_pay")["output"]["output"] == MASK, call(stored, "top_pay"))
check(person(call(stored, "people")["output"]["rows"], "p2")["properties"]["ssn"] == MASK, "a stored row's SSN")
check(call(stored, "by_ssn")["output"]["rows"][0]["properties"]["name"] == "Ada Lovelace", "a stored open property was masked")
check(person(stored["retrieval"]["ontology_packs"][0]["objects"], "p1")["properties"]["salary"] == MASK, "stored retrieval")
cleared_runs = ok(as_caller(CLEARED, "get", "/aip/agents/probe_agent/runs"), "a cleared caller reading the stored runs")
check(call(next(run for run in cleared_runs if run["run_id"] == cleared_inv["run_id"]), "top_pay")["output"]["output"] == 91000,
      "a cleared reader reads what was stored")

# A run stored before a function's output named its field is masked by the function it names.
with SessionLocal() as db:
    row = db.get(aip_agents.AgentToolRun, cleared_inv["run_id"])
    calls = [dict(item) for item in row.tool_calls]
    for item in calls:
        if item["tool"] == "top_pay":
            item["output"] = {"function_id": "top_pay", "output": 91000}
    row.tool_calls = calls
    db.commit()
legacy = next(run for run in ok(as_caller(VIEWER, "get", "/aip/agents/probe_agent/runs"), "legacy runs")
              if run["run_id"] == cleared_inv["run_id"])
check(call(legacy, "top_pay")["output"]["output"] == MASK, f"a legacy function output: {call(legacy, 'top_pay')}")

# A direct Python caller that names no mask reads as nobody in particular.
with SessionLocal() as db:
    direct = aip_agents._invoke_agent("probe_agent", aip_agents.InvokeRequest(prompt="people"), db)
check(all(row["properties"]["salary"] == MASK for row in call(direct, "people")["output"]["rows"]), "a direct call read raw rows")
no_raw(direct, "a direct call")

# A worker stores what nobody in particular may read, whoever submitted the job.
queued = ok(as_caller(CLEARED, "post", "/aip/agents/probe_agent/invoke/async", json={"prompt": "people toppay"}),
            "a cleared caller's async invocation", expected=202)
executed = ok(client.post("/aip/agents/workers/run-next", json={"worker_id": "probe-worker"}), "the worker runs it")
result = executed["result"]
check(result and call(result, "top_pay")["policy_decision"] == "DENIED", f"the worker took the top salary: {result}")
check(all(row["properties"]["salary"] == MASK for row in call(result, "people")["output"]["rows"]), "the worker's rows")
no_raw(executed, "the worker's run")
no_raw(ok(as_caller(CLEARED, "get", f"/api/v1/agents/tasks/{queued['id']}"), "the task read back"), "the task read back")

graph = ok(as_caller(CLEARED, "post", "/api/v1/agents/probe_agent/task-graphs", json={"prompt": "people toppay"}),
           "a cleared caller's task graph", expected=202)
for _ in range(10):
    if not ok(client.post("/aip/agents/workers/run-next", json={"worker_id": "probe-worker"}), "a graph stage")["job"]:
        break
task = ok(as_caller(CLEARED, "get", f"/api/v1/agents/tasks/{graph['id']}"), "the graph's synthesis")
check(task["status"] == "SUCCEEDED" and call(task["result"], "top_pay")["policy_decision"] == "DENIED", task)
no_raw(task, "the graph's synthesis")
context_id = graph["agent_task_graph"]["context_job_id"]
no_raw(ok(as_caller(CLEARED, "get", f"/api/v1/agents/tasks/{context_id}"), "the graph's context"), "the graph's context")

# A job result stored raw, before R16, is masked on read.
with SessionLocal() as db:
    job = db.get(platform_runtime.PlatformJob, context_id)
    job.result = {**job.result, "retrieval": cleared_inv["retrieval"]}
    db.commit()
legacy_task = ok(as_caller(VIEWER, "get", f"/api/v1/agents/tasks/{context_id}"), "a viewer reading a raw stored context")
check(person(legacy_task["result"]["retrieval"]["ontology_packs"][0]["objects"], "p1")["properties"]["salary"] == MASK,
      legacy_task["result"])
no_raw(legacy_task, "a raw stored context")
check(person(ok(as_caller(CLEARED, "get", f"/api/v1/agents/tasks/{context_id}"), "cleared")["result"]["retrieval"]
             ["ontology_packs"][0]["objects"], "p1")["properties"]["salary"] == 91000, "a cleared reader reads it raw")

# --- 5b: the function runner, the interface query and the Sentinel cases --------------------
ok(client.post("/ontology-functions", json={"id": "people_rows", "display_name": "People", "kind": "query",
    "object_type_id": "probe_person", "expression": {}}), "a query function", expected=201)
rows = ok(as_caller(OPERATOR, "post", "/ontology-functions/people_rows/run", json={"inputs": {}}),
          "an operator runs a query function", expected=201)["output"]["rows"]
check(len(rows) == 3 and all(row["properties"]["salary"] == MASK for row in rows), rows)
check(person(rows, "p3")["properties"]["name"] == "Cy Young", "an open property was masked in a function's rows")
refused(as_caller(OPERATOR, "post", "/ontology-functions/top_pay/run", json={"inputs": {}}), "an operator's top salary", ["salary"])
check(ok(as_caller(OPERATOR, "post", "/ontology-functions/headcount/run", json={"inputs": {}}), "a count",
         expected=201)["output"]["output"] == 3, "a count over a masked field reads no value")
check(ok(as_caller(CLEARED, "post", "/ontology-functions/top_pay/run", json={"inputs": {}}), "a cleared top salary",
         expected=201)["output"]["output"] == 91000, "a cleared caller takes the top salary")

ok(client.post("/interfaces", json={"id": "probe_payable", "display_name": "Payable", "properties": {
    "label": {"base_type": "string"}, "pay": {"base_type": "double"}}}), "an interface")
ok(client.post("/object-types/probe_person/implement-interface", json={
    "interface_id": "probe_payable", "property_mappings": {"label": "name", "pay": "salary"}}), "probe_person implements it")
found = ok(as_caller(OPERATOR, "post", "/interfaces/probe_payable/query-objects", json={}), "an operator's interface query")
check(found["count"] == 3 and all(obj["interface_properties"]["pay"] == MASK for obj in found["objects"]), found)
check({obj["interface_properties"]["label"] for obj in found["objects"]} == {"Ada Lovelace", "Cy Young"}, "open mapped names")
no_raw(found, "an operator's interface query")
refused(as_caller(OPERATOR, "post", "/interfaces/probe_payable/query-objects", json={"filters": {"pay": 91000}}),
        "an operator filtering the interface by pay", ["salary"])
check(ok(as_caller(OPERATOR, "post", "/interfaces/probe_payable/query-objects", json={"filters": {"label": "Cy Young"}}),
         "an open interface filter")["count"] == 1, "a filter on an open mapped property still runs")
cleared_found = ok(as_caller(CLEARED, "post", "/interfaces/probe_payable/query-objects", json={"filters": {"pay": 91000}}),
                   "a cleared interface filter")
check(cleared_found["count"] == 1 and cleared_found["objects"][0]["interface_properties"]["pay"] == 91000, cleared_found)

ok(client.post("/object-types", json={
    "id": "sentinel_case", "project_id": "default", "display_name": "Sentinel case", "description": "a masked informant",
    "properties": {"title": {"type": "string"}, "informant": {"type": "string", "sensitive": True}},
}), "create sentinel_case")
ok(client.post("/objects", json={"id": "case-1", "project_id": "default", "object_type_id": "sentinel_case",
                                 "properties": {"title": "Harbor", "informant": "777-88-9999"}}), "create case-1")
cases = ok(as_caller(VIEWER, "get", "/cases"), "a viewer's cases")
check([case["properties"] for case in cases] == [{"title": "Harbor", "informant": MASK}], cases)
check(ok(as_caller(VIEWER, "get", "/cases/case-1"), "a viewer's case")["properties"]["informant"] == MASK, "one case")
check(ok(as_caller(CLEARED, "get", "/cases/case-1"), "a cleared case")["properties"]["informant"] == "777-88-9999", "cleared")

# --- 5c: logic -----------------------------------------------------------------------------
ok(client.post("/action-types", json={
    "id": "set_pay", "project_id": "default", "display_name": "Set pay", "description": "masking probe",
    "parameters": {"object_id": {"type": "string"}, "salary": {"type": "number"}, "team": {"type": "string"}},
    "rules": {"object_mutations": [{"object_type_id": "probe_person", "object_id_param": "object_id",
                                    "set": {"salary": "$salary", "team": "$team"}}]},
}), "create set_pay")
LOGIC = {
    "lf_rows": [{"type": "object_query", "object_type_id": "probe_person", "output": "query"}],
    "lf_by_ssn": [{"type": "object_query", "object_type_id": "probe_person", "filters": {"ssn": "111-22-3333"}, "output": "query"}],
    "lf_top": [{"type": "object_aggregate", "object_type_id": "probe_person", "op": "max", "field": "salary", "output": "agg"}],
    "lf_count": [{"type": "object_aggregate", "object_type_id": "probe_person", "op": "count", "field": "salary",
                  "filters": {"team": "core"}, "output": "agg"}],
    "lf_context": [{"type": "retrieve_context", "object_types": ["probe_person"], "output": "context"}],
    "lf_context_ssn": [{"type": "retrieve_context", "object_types": ["probe_person"],
                        "filters": {"probe_person": {"ssn": "111-22-3333"}}, "output": "context"}],
    "lf_loop": [{"type": "for_each", "object_type_id": "probe_person", "item_var": "item",
                 "blocks": [{"type": "set_variable", "key": "last", "value": "$item"}]}],
    "lf_cond": [{"type": "conditional", "condition": {"object_count": {"object_type_id": "probe_person",
                 "filters": {"ssn": "111-22-3333"}}, "op": "gt", "value": 0},
                 "then": [{"type": "set_variable", "key": "hit", "value": True}]}],
    "lf_loop_ssn": [{"type": "for_each", "object_type_id": "probe_person", "filters": {"ssn": "111-22-3333"},
                     "blocks": [{"type": "set_variable", "key": "last", "value": "$item"}]}],
    "lf_branch": [{"type": "conditional", "condition": {},
                   "then": [{"type": "object_query", "object_type_id": "probe_person", "output": "query"}]}],
    "lf_loop_body": [{"type": "for_each", "items": [1],
                      "blocks": [{"type": "object_query", "object_type_id": "probe_person", "output": "query"}]}],
    "lf_explain": [{"type": "explain_object", "object_type_id": "probe_person", "object_id": "p1", "output": "explanation"}],
    "lf_scenario": [{"type": "run_scenario", "seed_object_ids": ["p1"], "overrides": {"p1": {"team": "research"}},
                     "output": "scenario"}],
    "lf_write": [{"type": "object_query", "object_type_id": "probe_person", "output": "query"},
                 {"type": "apply_action", "action_type_id": "set_pay",
                  "parameters": {"object_id": "p3", "salary": 70500, "team": "$query"}}],
    "lf_propose": [{"type": "object_query", "object_type_id": "probe_person", "output": "query"},
                   {"type": "propose_action", "action_type_id": "set_pay",
                    "parameters": {"object_id": "p3", "salary": "$query", "team": "core"}}],
    "lf_open_write": [{"type": "apply_action", "action_type_id": "set_pay",
                       "parameters": {"object_id": "p3", "salary": 70500, "team": "edge"}}],
}
for logic_id, blocks in LOGIC.items():
    ok(client.post("/logic-functions", json={"id": logic_id, "display_name": logic_id, "approval_required": False,
                                             "blocks": blocks}), f"create {logic_id}")


def run_logic(who, logic_id):
    return ok(as_caller(who, "post", f"/logic-functions/{logic_id}/run", json={"inputs": {}}), f"{logic_id} as {who.id}")


def failed_naming(run, words, label):
    check(run["status"] == "FAILED" and all(word in run["outputs"].get("error", "") for word in words),
          f"{label}: {run['status']} {run['outputs']}")
    no_raw(run, label)


run = run_logic(OPERATOR, "lf_rows")
check(run["status"] == "SUCCESS" and all(row["properties"]["salary"] == MASK for row in run["outputs"]["query"]["rows"]), run)
check(person(run["outputs"]["query"]["rows"], "p3")["properties"]["name"] == "Cy Young", "an open property was masked")
no_raw(run, "an operator's object query")
check(person(run_logic(CLEARED, "lf_rows")["outputs"]["query"]["rows"], "p1")["properties"]["salary"] == 91000, "cleared rows")
failed_naming(run_logic(OPERATOR, "lf_by_ssn"), ["ssn", "filter"], "a query filtered by the SSN")
check(run_logic(CLEARED, "lf_by_ssn")["outputs"]["query"]["count"] == 1, "a cleared caller filters by the SSN")
failed_naming(run_logic(OPERATOR, "lf_top"), ["salary", "aggregate"], "the top salary")
check(run_logic(CLEARED, "lf_top")["outputs"]["agg"]["value"] == 91000, "a cleared caller takes the top salary")
check(run_logic(OPERATOR, "lf_count")["outputs"]["agg"]["value"] == 3, "a count reads no value")
context = run_logic(OPERATOR, "lf_context")
check(all(obj["properties"]["ssn"] == MASK for obj in context["outputs"]["context"]["packs"][0]["objects"]), context)
no_raw(context, "a logic context pack")
failed_naming(run_logic(OPERATOR, "lf_context_ssn"), ["ssn"], "a context pack filtered by the SSN")
loop = run_logic(OPERATOR, "lf_loop")
check(loop["status"] == "SUCCESS" and loop["outputs"]["last"]["properties"]["salary"] == MASK, loop["outputs"])
no_raw(loop, "a loop over objects")
failed_naming(run_logic(OPERATOR, "lf_loop_ssn"), ["ssn", "filter"], "a loop over objects found by the SSN")
for logic_id in ("lf_branch", "lf_loop_body"):
    nested = run_logic(OPERATOR, logic_id)
    check(nested["status"] == "SUCCESS" and all(row["properties"]["ssn"] == MASK for row in nested["outputs"]["query"]["rows"]),
          f"{logic_id}: a nested block read raw rows: {nested['outputs']}")
    no_raw(nested, logic_id)
failed_naming(run_logic(OPERATOR, "lf_cond"), ["ssn", "filter"], "a condition counting by the SSN")
check(run_logic(CLEARED, "lf_cond")["outputs"].get("hit") is True, "a cleared caller's condition counts by the SSN")
explanation = run_logic(OPERATOR, "lf_explain")["outputs"]["explanation"]
check(explanation["object"]["properties"]["salary"] == MASK, explanation["object"])
check(explanation["duplicate_warnings"] and all({r["field"]: r for r in w["reasons"]}["ssn"]["left"] == MASK
                                                for w in explanation["duplicate_warnings"]), explanation["duplicate_warnings"])
no_raw(explanation, "a logic explain")
scenario = run_logic(OPERATOR, "lf_scenario")["outputs"]["scenario"]
check(scenario["baseline"]["p1"]["properties"]["salary"] == MASK and scenario["scenario_output"]["p1"]["properties"]["ssn"] == MASK,
      scenario)
check(scenario["impact"]["by_object"]["p1"]["properties"]["team"] == {"before": "core", "after": "research"}, scenario["impact"])
no_raw(scenario, "a logic scenario")

# A masked value read by the run is never written back, nor proposed, as `***`.
failed_naming(run_logic(OPERATOR, "lf_write"), ["masked value", "team"], "an action taking a masked row")
failed_naming(run_logic(OPERATOR, "lf_propose"), ["masked value", "salary"], "a proposal taking a masked row")
check(ok(client.get("/objects/probe_person/p3"), "p3 after")["properties"]["team"] == "core", "the refused write changed p3")
check(run_logic(OPERATOR, "lf_open_write")["status"] == "SUCCESS", "an action over open values still runs")
check(ok(client.get("/objects/probe_person/p3"), "p3 written")["properties"]["team"] == "edge", "the open write landed")

# Graded as the caller reads: a masked value fails its grader, so a grade cannot answer it.
GRADE = {"logic_function_id": "lf_rows", "cases": [{"id": "c1", "inputs": {}, "graders": [
    {"type": "exact_match", "path": "outputs.query.rows.0.properties.salary", "expected": 91000}]}]}
graded = ok(as_caller(OPERATOR, "post", "/aip/evals/grade-logic", json=GRADE), "an operator's grade")
check(graded["metrics"]["passed"] == 0, f"an operator's grade answered the salary: {graded['metrics']}")
no_raw(graded["cases"][0].get("results"), "an operator's grade results")
check(ok(as_caller(CLEARED, "post", "/aip/evals/grade-logic", json=GRADE), "a cleared grade")["metrics"]["passed"] == 1,
      "a cleared caller's grade reads the salary")
refused(as_caller(OPERATOR, "post", "/aip/evals/grade-logic", json={"logic_function_id": "lf_top", "cases": [
    {"id": "c1", "inputs": {}, "graders": [{"type": "numeric", "path": "outputs.agg.value", "op": "gte", "value": 90000}]}]}),
    "an operator grading the top salary", ["salary"])

# --- 5d: MCP -------------------------------------------------------------------------------
# The router asks `administer`, which a scoped token can hold without `view_sensitive`.
TOKEN = principal("mcp-token", "view", "administer")
CLEARED_TOKEN = principal("mcp-cleared", "view", "administer", "view_sensitive")


def mcp(who, tool, arguments, expected=200):
    response = (as_caller(who, "post", f"/mcp/tools/{tool}/call", json={"arguments": arguments}) if who
                else client.post(f"/mcp/tools/{tool}/call", json={"arguments": arguments}))
    return response if expected is None else ok(response, f"{tool} as {who.id if who else 'admin'}", expected)


ok(as_caller(OPERATOR, "post", "/mcp/tools/query_foundry_objects/call", json={"arguments": {}}),
   "an operator calling MCP", expected=403)
found = mcp(TOKEN, "query_foundry_objects", {"object_type_id": "probe_person"})["result"]["objects"]
check(len(found) == 3 and all(obj["properties"]["salary"] == MASK and obj["properties"]["ssn"] == MASK for obj in found), found)
check(person(found, "p3")["properties"]["name"] == "Cy Young", "MCP masked an open property")
no_raw(found, "a token's MCP query")
check(person(mcp(CLEARED_TOKEN, "query_foundry_objects", {"object_type_id": "probe_person"})["result"]["objects"], "p1")
      ["properties"]["salary"] == 91000, "a cleared token reads the salary")
check(person(mcp(None, "query_foundry_objects", {"object_type_id": "probe_person"})["result"]["objects"], "p2")
      ["properties"]["ssn"] == "111-22-3334", "the administrator reads the SSN over MCP")
refused(mcp(TOKEN, "query_foundry_objects", {"object_type_id": "probe_person", "filters": {"ssn": "111-22-3333"}},
            expected=None), "an MCP query filtered by the SSN", ["ssn"])
check(mcp(TOKEN, "query_foundry_objects", {"object_type_id": "probe_person", "filters": {"name": "Ada Lovelace"}})
      ["result"]["count"] == 2, "an open MCP filter")
check(mcp(CLEARED_TOKEN, "query_foundry_objects", {"object_type_id": "probe_person", "filters": {"ssn": "111-22-3333"}})
      ["result"]["count"] == 1, "a cleared token filters by the SSN")

by_team = mcp(TOKEN, "aggregate_foundry_objects", {"object_type_id": "probe_person", "group_by": "team"})["result"]["groups"]
check({g["group"]: g["count"] for g in by_team} == {"core": 2, "edge": 1}, by_team)
counted = mcp(TOKEN, "aggregate_foundry_objects",
              {"object_type_id": "probe_person", "group_by": "team", "metric": "salary", "agg": "count"})
check(all("value" not in g for g in counted["result"]["groups"]), counted)
for arguments, fields, label in (
        ({"group_by": "ssn"}, ["ssn"], "grouped by the SSN"),
        ({"group_by": "team", "metric": "salary", "agg": "sum"}, ["salary"], "summing the salary"),
        ({"group_by": "team", "metric": "salary", "agg": "max"}, ["salary"], "taking the top salary"),
        ({"group_by": "team", "filters": [{"field": "ssn", "op": "eq", "value": "111-22-3333"}]}, ["ssn"],
         "filtered by the SSN"),
):
    refused(mcp(TOKEN, "aggregate_foundry_objects", {"object_type_id": "probe_person", **arguments}, expected=None),
            f"an MCP aggregate {label}", fields)
summed = mcp(CLEARED_TOKEN, "aggregate_foundry_objects",
             {"object_type_id": "probe_person", "group_by": "team", "metric": "salary", "agg": "sum"})["result"]["groups"]
check({g["group"]: g["value"] for g in summed}["core"] == 143000, f"a cleared token sums the salary: {summed}")

# --- 5e: the model gateway -----------------------------------------------------------------
from app import model_gateway  # noqa: E402

captured = []


class CapturingAdapter:
    def infer(self, provider, request, context):
        captured.append(context)
        return {"content": "noted", "structured_output": {}, "usage": {}, "provider_trace": {"adapter": "capture"}}


real_adapter = model_gateway._adapter
model_gateway._adapter = lambda provider: CapturingAdapter() if provider.provider_type != "deterministic" else real_adapter(provider)
ok(client.post("/models/gateway/providers", json={
    "id": "probe_external", "project_id": "default", "display_name": "Probe external", "provider_type": "local_http",
    "base_url": "http://model.test/v1", "secret_ref": "PROBE_MODEL_KEY", "configuration": {"external_calls_enabled": True},
}), "create the external provider", expected=201)
ok(client.post("/models/gateway/providers", json={
    "id": "probe_deterministic", "project_id": "default", "display_name": "Probe deterministic",
}), "create the deterministic provider", expected=201)


def infer(who, provider_id, fields=(), expected=200):
    response = as_caller(who, "post", "/models/gateway/infer", json={
        "project_id": "default", "provider_id": provider_id, "model_name": "probe-model",
        "messages": [{"role": "user", "content": "review this person"}],
        "ontology_objects": [{"object_type_id": "probe_person", "object_id": "p1", "fields": list(fields)}],
    })
    return response if expected is None else ok(response, f"{provider_id} as {who.id}", expected)


run = infer(OPERATOR, "probe_external")
sent = captured[-1][0]["properties"]
check(sent["salary"] == MASK and sent["ssn"] == MASK and sent["name"] == "Ada Lovelace", f"the provider was sent {sent}")
check(run["policy_decision"]["sensitive_context"] == "masked", run["policy_decision"])
no_raw([captured[-1], run], "an operator's inference")
sent_before = len(captured)
refused(infer(OPERATOR, "probe_external", ["name", "salary"], expected=None), "an operator naming the salary", ["salary"])
check(len(captured) == sent_before, "a refused inference reached the provider")
named = infer(OPERATOR, "probe_external", ["name"])
check(captured[-1][0]["properties"] == {"name": "Ada Lovelace"}, captured[-1])
check(named["status"] == "SUCCEEDED", named)

# A cleared caller's context goes raw, as before R16; whether it may reach an external provider is D2b.
cleared_run = infer(CLEARED, "probe_external", ["salary"])
check(captured[-1][0]["properties"] == {"salary": 91000}, f"a cleared caller sent {captured[-1]}")
check(cleared_run["policy_decision"]["sensitive_context"] == "raw", cleared_run["policy_decision"])

# The deterministic digest is stored for every viewer, so it hashes what a viewer may read.
digests = []
for who in (OPERATOR, CLEARED):
    deterministic = infer(who, "probe_deterministic")
    digests.append(next(step for step in deterministic["trace"] if step["step"] == "provider")["digest"])
check(digests[0] == digests[1], f"a cleared caller's digest hashed the raw values: {digests}")
runs = ok(as_caller(VIEWER, "get", "/models/gateway/runs"), "a viewer's gateway runs")["runs"]
check(len(runs) >= 5, f"{len(runs)} runs listed")
no_raw(runs, "a viewer's gateway runs")
model_gateway._adapter = real_adapter

print(f"property masking agents verified: {passed} assertions passed")
