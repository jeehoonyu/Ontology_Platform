"""A handler that returns raw objects must raise the count, and one that masks, or answers no value, must not.

Also this check's home: `audit_property_masking` declares `every suite run`.

R16 of `GOAL_REPAIR_2026-08-23.md`. The ratchet counts route handlers that read objects, never
consult `property_masking`, and can hand back something they read. The rule is run here over
synthetic modules, so it is shown to count a raw reader, to clear a masked one, one that masks
through a helper in its own module and one that masks through a class it imports from another; to
leave alone a handler that reads no object; to follow a value into a handler's answer through
names, loops, containers, closures, a helper of its own module, a `raise` and a `yield`, and to
clear one that answers only counts, ids, existence or the caller's own input; and to hold its
allowlist to the code it was read against. Then over the tree, which must hold its ceiling, and
whose masked routes from steps 1 to 3 must be among the cleared.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit_property_masking  # noqa: E402
from audit_property_masking import (BASELINE, REPO_ROOT, read, unmasked_handlers,  # noqa: E402
                                    value_returning_handlers)

checks = 0


def check(condition, message):
    global checks
    assert condition, message
    checks += 1


SYNTHETIC = '''
from fastapi import APIRouter
from . import models, property_masking
router = APIRouter()


def _mask_for(db, principal):
    return property_masking.for_principal(db, principal)


@router.get("/raw/{object_id}")
def raw_reader(object_id, db=None):
    return db.get(models.ObjectInstance, object_id)


@router.post("/raw-set")
def raw_set(db=None):
    return runtime.query_object_set(db, object_type_id="t")


@router.get("/masked/{object_id}")
def masked_reader(object_id, db=None, principal=None):
    mask = property_masking.for_principal(db, principal)
    return mask.object(db.get(models.ObjectInstance, object_id))


@router.get("/helper/{object_id}")
def helper_reader(object_id, db=None, principal=None):
    return _mask_for(db, principal).object(db.get(models.ObjectInstance, object_id))


@router.delete("/raw/{object_id}")
def raw_delete(object_id, db=None):
    db.delete(db.get(models.ObjectInstance, object_id))


@router.get("/links")
def no_objects(db=None):
    return db.query(models.LinkInstance).all()


def not_a_route(db=None):
    return db.query(models.ObjectInstance).all()
'''

with tempfile.TemporaryDirectory() as scratch:
    Path(scratch, "synthetic_reads.py").write_text(SYNTHETIC, encoding="utf-8")
    Path(scratch, "property_masking.py").write_text("@router.get('/x')\ndef x():\n    return ObjectInstance\n", encoding="utf-8")
    reading = read(Path(scratch))
check(reading["object_readers"] == 4, f"four handlers read objects; counted {reading['object_readers']}: {reading['sites']}")
check(sorted(unmasked_handlers(reading)) == ["synthetic_reads.py:raw_reader", "synthetic_reads.py:raw_set"],
      f"the raw readers are the two counted: {sorted(unmasked_handlers(reading))}")
check(reading["masked_readers"] == 2, "a handler naming the mask, and one calling a helper that does, are cleared")
check(reading["modules"] == {"synthetic_reads.py": 2}, f"the mask module itself is never scanned: {reading['modules']}")
check(sorted(value_returning_handlers(reading)) == ["synthetic_reads.py:raw_reader", "synthetic_reads.py:raw_set"],
      "a raw reader hands back what it read, so both are counted")

# --- what a handler answers --------------------------------------------------------------------
# Each handler reads objects and never names the mask; the flow decides whether what it read can
# reach its answer. `VALUES` must each be counted, `NO_VALUES` must each be cleared.
FLOWS = '''
from fastapi import APIRouter, HTTPException
from sqlalchemy import func
from . import models, notepad as _notepad
from .notepad import LiveScope
router = APIRouter()


def _values(rows):
    return [row.properties for row in rows]


def _tally(rows):
    return len(rows)


@router.get("/v/properties/{object_id}")
def returns_properties(object_id, db=None):
    obj = db.get(models.ObjectInstance, object_id)
    return {"id": obj.id, "properties": obj.properties}


@router.get("/v/loop")
def returns_through_a_loop(db=None):
    out = []
    for obj in db.query(models.ObjectInstance).all():
        out.append({"id": obj.id, "salary": (obj.properties or {}).get("salary")})
    return {"rows": out}


@router.get("/v/helper")
def returns_through_a_helper(db=None):
    return _values(db.query(models.ObjectInstance).filter(models.ObjectInstance.project_id == "p").all())


@router.get("/v/closure")
def returns_through_a_closure(db=None):
    def first():
        return db.query(models.ObjectInstance).first()
    found = first()
    return {"found": found}


@router.get("/v/key")
def returns_a_value_key(db=None):
    latest = db.query(models.ObjectChangeEvent).first()
    return {"after": latest.after_state, "sequence": latest.object_version}


@router.get("/v/get")
def returns_a_value_get(db=None):
    snaps = _timeline(db, "t", "o")
    return [snap.get("properties") for snap in snaps]


@router.post("/v/raise")
def raises_a_value(db=None):
    obj = db.query(models.ObjectInstance).first()
    raise HTTPException(status_code=409, detail=f"taken by {obj.properties['ssn']}")


@router.get("/v/stream")
def yields_rows(db=None):
    for event in db.query(models.PlatformEventLog).yield_per(100):
        yield event.payload


@router.get("/v/group")
def returns_group_keys(db=None):
    groups = {}
    for (properties,) in db.query(models.ObjectInstance.properties):
        groups[(properties or {}).get("ssn")] = 1
    return sorted(groups)


@router.get("/n/count")
def answers_a_count(db=None):
    total = db.query(models.ObjectInstance).filter(models.ObjectInstance.project_id == "p").count()
    grouped = dict(db.query(models.ObjectInstance.object_type_id, func.count(models.ObjectInstance.id))
                   .group_by(models.ObjectInstance.object_type_id).all())
    latest = db.query(func.max(models.PlatformEventLog.sequence)).scalar()
    return {"total": total, "by_type": grouped, "latest": latest, "rows": _tally(db.query(models.ObjectInstance).all())}


@router.get("/n/ids")
def answers_ids(db=None):
    rows = db.query(models.ObjectInstance).order_by(models.ObjectInstance.id).limit(5).all()
    snaps = _timeline(db, "t", "o")
    return {"ids": [row.id for row in rows], "last": rows[-1].id if rows else None,
            "events": [{"id": snap.get("id"), "seq": snap.get("seq")} for snap in snaps]}


@router.post("/n/exists")
def answers_the_callers_input(body, db=None):
    existing = db.get(models.ObjectInstance, body.id)
    if existing is not None or not db.query(models.ObjectInstance).first():
        raise HTTPException(status_code=409, detail=f"{body.id} already exists")
    return {"id": body.id, "properties": body.properties}


@router.post("/n/keys")
def answers_how_many_hold_a_key(body, db=None):
    held = 0
    for instance in db.query(models.ObjectInstance.properties).yield_per(1000):
        held += sum(1 for name in body.names if name in (instance.properties or {}))
    return {"held": held}


@router.post("/n/specs")
def answers_counts_over_a_table_of_models(body, db=None):
    specs = [("objects", models.ObjectInstance), ("links", models.LinkInstance)]
    counts = {}
    for key, model in specs:
        counts[key] = db.query(model).count()
    return counts


@router.get("/m/live/{document_id}")
def masked_through_an_imported_class(document_id, db=None, principal=None):
    scope = _notepad.LiveScope(db, principal)
    return [scope.properties(obj) for obj in db.query(models.ObjectInstance).all()]


@router.get("/m/name/{document_id}")
def masked_through_an_imported_name(document_id, db=None, principal=None):
    scope = LiveScope(db, principal)
    return [scope.properties(obj) for obj in db.query(models.ObjectInstance).all()]
'''
NOTEPAD = '''
from . import property_masking


class LiveScope:
    def __init__(self, db, principal):
        self.mask = property_masking.for_principal(db, principal)
'''
VALUES = {"returns_properties", "returns_through_a_loop", "returns_through_a_helper", "returns_through_a_closure",
          "returns_a_value_key", "returns_a_value_get", "raises_a_value", "yields_rows", "returns_group_keys"}
NO_VALUES = {"answers_a_count", "answers_ids", "answers_the_callers_input", "answers_how_many_hold_a_key",
             "answers_counts_over_a_table_of_models"}
MASKED = {"masked_through_an_imported_class", "masked_through_an_imported_name"}

with tempfile.TemporaryDirectory() as scratch:
    Path(scratch, "flows.py").write_text(FLOWS, encoding="utf-8")
    Path(scratch, "notepad.py").write_text(NOTEPAD, encoding="utf-8")
    flows = read(Path(scratch), allowlist={})
by_handler = {site["handler"]: site for site in flows["sites"]}
check(set(by_handler) == VALUES | NO_VALUES | MASKED, f"every synthetic handler is read: {sorted(by_handler)}")
for name in sorted(MASKED):
    check(by_handler[name]["masked"], f"{name} uses a mask helper of another module, and is masked")
for name in sorted(VALUES):
    check(not by_handler[name]["masked"] and by_handler[name]["returns_values"],
          f"{name} hands back what it read, and must be counted")
for name in sorted(NO_VALUES):
    check(not by_handler[name]["masked"] and not by_handler[name]["returns_values"],
          f"{name} answers no property value, and must not be counted")
check(flows["value_returning_readers"] == len(VALUES) and flows["value_free_readers"] == len(NO_VALUES),
      f"the counts follow the verdicts: {flows['value_returning_readers']} counted, {flows['value_free_readers']} cleared")

# --- the allowlist ----------------------------------------------------------------------------
# An entry clears a counted handler only while the handler is as it was read; a stale entry fails.
with tempfile.TemporaryDirectory() as scratch:
    Path(scratch, "flows.py").write_text(FLOWS, encoding="utf-8")
    Path(scratch, "notepad.py").write_text(NOTEPAD, encoding="utf-8")
    pinned = by_handler["returns_a_value_key"]["fingerprint"]
    held = read(Path(scratch), allowlist={"flows.py:returns_a_value_key": {"reason": "r", "fingerprint": pinned}})
    check(held["allowlisted_readers"] == 1 and not held["allowlist_problems"]
          and "flows.py:returns_a_value_key" not in value_returning_handlers(held),
          "a pinned entry clears the handler it was read against")
    Path(scratch, "flows.py").write_text(FLOWS.replace('"sequence": latest.object_version',
                                                       '"sequence": latest.object_version, "before": latest.before_state'),
                                         encoding="utf-8")
    moved = read(Path(scratch), allowlist={"flows.py:returns_a_value_key": {"reason": "r", "fingerprint": pinned}})
    check(len(moved["allowlist_problems"]) == 1 and "changed since it was allowlisted" in moved["allowlist_problems"][0]
          and "flows.py:returns_a_value_key" in value_returning_handlers(moved),
          f"a handler that changed after it was allowlisted is counted again, and fails: {moved['allowlist_problems']}")
    stale = read(Path(scratch), allowlist={"flows.py:answers_ids": {"reason": "r", "fingerprint": "x"},
                                           "flows.py:gone": {"reason": "r", "fingerprint": "x"},
                                           "flows.py:masked_through_an_imported_class": {"reason": "r", "fingerprint": "x"}})
    check(len(stale["allowlist_problems"]) == 3 and all("remove the entry" in problem for problem in stale["allowlist_problems"]),
          f"an entry for a cleared, missing or masked handler fails: {stale['allowlist_problems']}")
    Path(scratch, "flows.py").write_text("\n\n# a comment\n" + FLOWS, encoding="utf-8")
    shifted = read(Path(scratch), allowlist={})
    check({site["handler"]: site.get("fingerprint") for site in shifted["sites"]}["returns_a_value_key"] == pinned,
          "the pin does not move with a comment or a line shift")

# --- the tree ------------------------------------------------------------------------------
live = read()
baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
ceiling = baseline["unmasked_object_readers_ceiling"]
check(live["value_returning_readers"] <= ceiling,
      f"{live['value_returning_readers']} raw readers, above the ceiling of {ceiling}: {sorted(value_returning_handlers(live))}")
check(not live["allowlist_problems"], f"the allowlist matches the code it was read against: {live['allowlist_problems']}")
check(baseline["provenance"]["recorded_at"], "the baseline is dated")
if ceiling == 0:
    goal = (REPO_ROOT / "docs" / "GOAL_REPAIR_2026-08-23.md").read_text(encoding="utf-8")
    row = next(line for line in goal.splitlines() if line.startswith("| **R16** |"))
    check("**Met**" in row, "a zero ceiling means R16 is met; its row in GOAL_REPAIR must say so")
# The sixteen read on 2026-12-24 and again on 2026-12-28 (GOAL_REPAIR R16): thirteen answer no
# value the flow can follow, three are allowlisted, and the two Notepad renders mask through LiveScope.
verdicts = {f"{site['module']}:{site['handler']}": ("masked" if site["masked"] else "allowlisted" if site.get("allowlisted")
                                                    else "values" if site["returns_values"] else "free")
            for site in live["sites"]}
for handler in ("notepad.py:render_document", "notepad_ops.py:render_full"):
    check(verdicts.get(handler) == "masked", f"{handler} masks through LiveScope: {verdicts.get(handler)}")
for handler in ("event_outbox.py:enqueue_event_stream_binding", "event_outbox.py:outbox_summary",
                "industrial_workflow.py:onboard_asset_reliability", "industrial_workflow.py:asset_reliability_state",
                "industrial_workflow.py:industrial_asset_reliability_workflow_state",
                "investigations.py:investigation_timeline", "main.py:create_object_instance",
                "ontology_core.py:undo_action_log", "ontology_packages.py:rollback_package_installation",
                "ops_control.py:link_incident_object", "platform_runtime.py:ontology_change_impact",
                "system_hardening.py:event_consistency", "system_hardening.py:import_project"):
    check(verdicts.get(handler) in {"free", "masked"}, f"{handler} answers no property value: {verdicts.get(handler)}")
for handler in audit_property_masking.ALLOWLIST:
    check(verdicts.get(handler) == "allowlisted", f"{handler} is held by its pin: {verdicts.get(handler)}")
    check(audit_property_masking.ALLOWLIST[handler]["reason"].strip(), f"{handler} says why it is allowlisted")
cleared = {f"{site['module']}:{site['handler']}" for site in live["sites"] if site["masked"]}
for handler in ("main.py:get_object_instance", "main.py:aggregate_object_sets", "main.py:render_gis_map_layer",
                "object_explorer_ops.py:object_explorer_query", "decision_intelligence.py:object_diff",
                "decision_intelligence.py:create_entity_resolution_job", "event_outbox.py:list_event_log",
                "ontology_runtime_v1.py:object_history", "main.py:get_agent_context", "main.py:run_agent_session",
                "main.py:run_eval_suite", "aip_agents.py:invoke_agent", "aip_agents.py:run_next_agent_job",
                "aip_agents.py:list_agent_runs", "ontology_functions.py:run_ontology_function",
                "ontology_interfaces_ops.py:query_objects", "main.py:list_sentinel_cases", "main.py:get_sentinel_case"):
    check(handler in cleared, f"{handler} masks, and the audit must see that it does")

check(audit_property_masking.main.__module__ == "audit_property_masking", "the audit's entry point is importable")
sys.argv = ["audit_property_masking"]
check(audit_property_masking.main() == 0, "the audit passes on the tree")

print(f"property masking audit verified: {checks} assertions passed")
