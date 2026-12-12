"""R16 of GOAL_REPAIR, step 2: what an object was, and what was said about it, is masked as it is.

The current state was masked on two routes; every record of a past state was not. A viewer read a
masked salary from the timeline, the diff between two snapshots, Explain, an entity-resolution
candidate's reasons, a scenario's baseline, the outbox, the event log and its stream, and from a
stream record a binding had copied. An accepted merge wrote the conflicting SSN into the canonical
object's lineage, which every read returns as metadata. This drives each as a viewer, a caller
holding `view_sensitive`, and the local administrator.
"""

import asyncio
import json
import os
import tempfile


tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'property_masking_history.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import event_outbox  # noqa: E402
from app.database import SessionLocal  # noqa: E402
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
OPERATOR = principal("operator", "view", "execute")
CLEARED = principal("cleared", "view", "execute", "view_sensitive")


def as_caller(who, method, path, **kwargs):
    app.dependency_overrides[current_principal] = lambda: who
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(current_principal, None)


RAW = ["91000", "93000", "52000", "111-22-3333", "111-22-3334", "99000"]


def no_raw(payload, label):
    text = json.dumps(payload, default=str)
    leaked = [value for value in RAW if value in text]
    check(not leaked, f"{label} carried {leaked}")


# --- seed, as the local administrator ---------------------------------------------------
ok(client.post("/streams", json={
    "id": "probe-changes", "project_id": "default", "display_name": "Probe changes",
    "schema": {"event_type": "string", "object_type_id": "string", "occurred_at": "number"},
}), "target stream")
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
ok(client.post("/api/v1/event-stream-bindings", json={
    "id": "probe-cdc", "project_id": "default", "display_name": "Probe CDC", "target_stream_id": "probe-changes",
    "topics": ["ontologyos.object_change"], "aggregate_types": ["ontology_object"], "object_type_ids": ["probe_person"],
}), "binding", expected=201)
for object_id, name, salary, ssn in (("p1", "Ada Lovelace", 91000, "111-22-3333"),
                                     ("p2", "Ada Lovelace", 52000, "111-22-3334"),
                                     ("p3", "Cy Young", 70500, "777-88-9999")):
    ok(client.post("/objects", json={
        "id": object_id, "project_id": "default", "object_type_id": "probe_person",
        "properties": {"personId": object_id, "name": name, "team": "core", "salary": salary, "ssn": ssn},
    }), f"create {object_id}")
ok(client.post("/action-types", json={
    "id": "set_pay", "project_id": "default", "display_name": "Set pay", "description": "masking probe",
    "parameters": {"object_id": {"type": "string"}, "salary": {"type": "number"}, "team": {"type": "string"}},
    "rules": {"object_mutations": [{"object_type_id": "probe_person", "object_id_param": "object_id",
                                    "set": {"salary": "$salary", "team": "$team"}}]},
}), "create set_pay")
ok(client.post("/actions/execute", json={
    "action_type_id": "set_pay", "parameters": {"object_id": "p1", "salary": 93000, "team": "platform"},
    "idempotency_key": "mask-history-1",
}), "raise p1's salary and move their team")
for _ in range(200):
    if not ok(client.post("/api/v1/outbox/workers/run-next", json={"worker_id": "probe"}), "publish")["claimed"]:
        break
else:
    raise AssertionError("the outbox did not drain")
routed = ok(client.post("/api/v1/event-stream-bindings/probe-cdc/route", json={"max_events": 100}), "route")
check(routed["routed"] >= 4, routed)
job = ok(client.post("/entity-resolution/jobs", json={
    "project_id": "default", "object_type_id": "probe_person", "fields": ["name", "ssn"], "threshold": 70,
}), "entity resolution job")
ok(client.post("/decision/scenarios", json={
    "id": "probe-scenario", "project_id": "default", "seed_object_ids": ["p1"],
    "overrides": {"p1": {"salary": 99000, "team": "research"}},
}), "scenario")

# --- the timeline and the diff --------------------------------------------------------------
timeline = ok(as_caller(VIEWER, "get", "/temporal/objects/probe_person/p1/timeline"), "a viewer's timeline")["timeline"]
check(len(timeline) >= 2, f"{len(timeline)} snapshots")
for snapshot in timeline:
    check(snapshot["properties"]["salary"] == MASK and snapshot["properties"]["ssn"] == MASK, snapshot)
    check(snapshot["properties"]["name"] == "Ada Lovelace", snapshot)
diff = ok(as_caller(VIEWER, "get", "/temporal/objects/probe_person/p1/diff"), "a viewer's diff")
check(diff["changed"]["properties"]["salary"] == {"before": MASK, "after": MASK}, diff["changed"])
check(diff["changed"]["properties"]["team"] == {"before": "core", "after": "platform"}, diff["changed"])
check(diff["after"]["properties"]["salary"] == MASK and diff["before"]["properties"]["ssn"] == MASK, diff)
no_raw(diff, "a viewer's diff")
admin_diff = ok(client.get("/temporal/objects/probe_person/p1/diff"), "the administrator's diff")
check(admin_diff["changed"]["properties"]["salary"] == {"before": 91000, "after": 93000}, admin_diff["changed"])

# --- entity resolution, explain, evaluate ---------------------------------------------------
candidates = ok(as_caller(VIEWER, "get", f"/entity-resolution/jobs/{job['id']}/candidates"), "a viewer's candidates")["candidates"]
check(len(candidates) == 1 and sorted(candidates[0]["object_ids"]) == ["p1", "p2"], candidates)
reasons = {reason["field"]: reason for reason in candidates[0]["reasons"]}
check(reasons["ssn"]["left"] == MASK and reasons["ssn"]["right"] == MASK, reasons)
check(reasons["name"]["left"] == "Ada Lovelace", reasons)
check(all(obj["properties"]["ssn"] == MASK for obj in candidates[0]["objects"]), candidates[0]["objects"])
no_raw(candidates, "a viewer's candidates")
cleared_candidates = ok(as_caller(CLEARED, "get", f"/entity-resolution/jobs/{job['id']}/candidates"), "cleared candidates")
check({r["field"]: r for r in cleared_candidates["candidates"][0]["reasons"]}["ssn"]["left"] in {"111-22-3333", "111-22-3334"},
      cleared_candidates["candidates"][0]["reasons"])

explain = ok(as_caller(VIEWER, "get", "/decision/objects/probe_person/p1/explain"), "a viewer's explain")
check(explain["object"]["properties"]["salary"] == MASK, explain["object"])
check(explain["duplicate_warning_count"] == 1, explain["duplicate_warning_count"])
no_raw(explain, "a viewer's explain")

EDITOR = principal("editor", "view", "edit")
editor_job = ok(as_caller(EDITOR, "post", "/entity-resolution/jobs", json={
    "project_id": "default", "object_type_id": "probe_person", "fields": ["name", "ssn"], "threshold": 70,
}), "an uncleared editor's entity resolution job")
check(len(editor_job["candidates"]) == 1, editor_job["candidates"])
no_raw(editor_job, "an uncleared editor's entity resolution job")

evaluated = ok(as_caller(OPERATOR, "post", "/decision/evaluate", json={
    "project_id": "default", "object_type_id": "probe_person"}), "an operator's evaluate")
check(len(evaluated["findings"]) == 3, len(evaluated["findings"]))
no_raw(evaluated["findings"], "an operator's findings")
cleared_eval = ok(as_caller(CLEARED, "post", "/decision/evaluate", json={
    "project_id": "default", "object_type_id": "probe_person"}), "a cleared evaluate")
check({f["object_id"]: f["object"]["properties"]["salary"] for f in cleared_eval["findings"]}["p1"] == 93000, cleared_eval["findings"])

# --- scenarios ------------------------------------------------------------------------------
scenario = ok(as_caller(VIEWER, "get", "/decision/scenarios/probe-scenario"), "a viewer's scenario")
check(scenario["baseline"]["p1"]["properties"]["salary"] == MASK, scenario["baseline"])
check(scenario["scenario_output"]["p1"]["properties"]["team"] == "research", scenario["scenario_output"])
check(scenario["overrides"]["p1"] == {"salary": MASK, "team": "research"}, scenario["overrides"])
check(scenario["impact"]["by_object"]["p1"]["properties"]["salary"] == {"before": MASK, "after": MASK}, scenario["impact"])
check(scenario["impact"]["by_object"]["p1"]["properties"]["team"] == {"before": "platform", "after": "research"}, scenario["impact"])
no_raw(scenario, "a viewer's scenario")
run = ok(as_caller(OPERATOR, "post", "/decision/scenarios/probe-scenario/run"), "an operator's scenario run")
no_raw(run, "an operator's scenario run")

# --- the outbox, the log, the stream, and what a binding copied ------------------------------
outbox = ok(as_caller(VIEWER, "get", "/api/v1/outbox/events?project_id=default"), "a viewer's outbox")["events"]
changes = [event for event in outbox if event["topic"] == "ontologyos.object_change" and event["payload"]["object_type_id"] == "probe_person"]
check(len(changes) >= 4, len(changes))
for event in changes:
    after = event["payload"]["after_state"]
    check(after["salary"] == MASK and after["name"], after)
no_raw(outbox, "a viewer's outbox")
admin_outbox = ok(client.get("/api/v1/outbox/events?project_id=default"), "the administrator's outbox")["events"]
check(any(e["payload"].get("after_state", {}).get("salary") == 93000 for e in admin_outbox), "the administrator sees the raise")

log = ok(as_caller(VIEWER, "get", "/api/v1/events/log?project_id=default"), "a viewer's event log")
check(any(e["topic"] == "ontologyos.object_change" for e in log["events"]), log["count"])
no_raw(log, "a viewer's event log")


async def streamed_changes(who):
    """Every probe_person change the stream sends before it would wait for more."""
    response = event_outbox.stream_event_log(project_id="default", after_sequence=0, last_event_id=None, principal=who)
    found = []
    for _ in range(len(log["events"])):
        event = json.loads((await response.body_iterator.__anext__()).split("data: ", 1)[1])
        if event["topic"] == "ontologyos.object_change" and event["payload"]["object_type_id"] == "probe_person":
            found.append(event)
    await response.body_iterator.aclose()
    return found


streamed = asyncio.run(streamed_changes(VIEWER))
check(len(streamed) >= 4, len(streamed))
check(all(event["payload"]["after_state"]["salary"] == MASK for event in streamed), streamed)
no_raw(streamed, "a viewer's stream")
check(any(event["payload"]["after_state"]["salary"] == 93000 for event in asyncio.run(streamed_changes(CLEARED))),
      "a cleared stream is raw")

records = ok(as_caller(VIEWER, "get", "/streams/probe-changes/records"), "a viewer's stream records")
check(len(records) >= 4, len(records))
no_raw(records, "the records a binding copied")
check(all(r["payload"]["payload"]["after_state"]["name"] for r in records), "unmasked fields survive the copy")

# --- an accepted merge writes the conflict into lineage ------------------------------------
accepted = ok(as_caller(OPERATOR, "post", f"/entity-resolution/candidates/{candidates[0]['id']}/accept",
                        json={"merged_object_id": "p1"}), "an operator accepts the merge")
no_raw(accepted, "the accepted candidate")
with SessionLocal() as db:
    from app import models
    lineage = db.get(models.ObjectInstance, "p1").lineage
check(lineage["merge_conflicts"]["p2"]["ssn"] == "111-22-3334", lineage)
v1 = ok(as_caller(VIEWER, "post", "/api/v1/objects/query", json={
    "project_id": "default", "object_type_id": "probe_person", "include_lineage": True,
    "filters": [{"field": "id", "operator": "eq", "value": "p1"}]}), "a viewer's v1 query with lineage")
check(v1["objects"][0]["lineage"]["merge_conflicts"]["p2"]["ssn"] == MASK, v1["objects"][0]["lineage"])
no_raw(v1, "a viewer's v1 query with lineage")
merged_diff = ok(as_caller(VIEWER, "get", "/temporal/objects/probe_person/p1/diff"), "a viewer's diff of the merge")
no_raw(merged_diff, "a viewer's diff of the merge")
check(merged_diff["changed"]["lineage"]["merge_conflicts"]["after"]["p2"]["ssn"] == MASK, merged_diff["changed"]["lineage"])
graph = ok(as_caller(VIEWER, "post", "/api/v1/graph/query", json={"project_id": "default", "seed_object_ids": ["p1"]}), "graph")
no_raw(graph, "a viewer's graph")
split = ok(as_caller(OPERATOR, "post", "/entity-resolution/objects/p1/split", json={"reason": "probe"}), "split")
no_raw(split, "a split")

# --- the worker and replay answer whoever ran them --------------------------------------------
ok(client.post("/objects", json={"id": "p4", "project_id": "default", "object_type_id": "probe_person",
                                 "properties": {"personId": "p4", "name": "Dee", "salary": 99000, "ssn": "111-22-3333"}}), "create p4")
with SessionLocal() as db:
    p4_event = db.query(event_outbox.EventOutbox).filter(
        event_outbox.EventOutbox.topic == "ontologyos.object_change", event_outbox.EventOutbox.aggregate_id == "p4").one().id
worked = ok(as_caller(OPERATOR, "post", "/api/v1/outbox/workers/run-next", json={"worker_id": "operator", "event_id": p4_event}),
            "an operator publishes p4's change")
check(worked["claimed"] and worked["outbox"]["payload"]["after_state"]["salary"] == MASK, worked["outbox"])
check(worked["event"]["payload"]["after_state"]["ssn"] == MASK, worked["event"])
no_raw(worked, "an operator's publish")
replayed = ok(as_caller(OPERATOR, "post", f"/api/v1/outbox/events/{p4_event}/replay", json={}), "an operator replays it")
no_raw(replayed, "an operator's replay")

print(f"property masking history verified: {passed} assertions passed")
