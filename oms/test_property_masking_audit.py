"""A handler that returns raw objects must raise the count, and one that masks must not.

Also this check's home: `audit_property_masking` declares `every suite run`.

R16 of `GOAL_REPAIR_2026-08-23.md`, step 3. The ratchet counts route handlers that read objects
and never consult `property_masking`. The rule is run here over a synthetic module, so it is shown
to count a raw reader, to clear a masked one and one that masks through a helper in its own module,
and to leave alone a handler that reads no object; then over the tree, which must hold its
ceiling, and whose masked routes from steps 1 to 3 must be among the cleared.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit_property_masking  # noqa: E402
from audit_property_masking import BASELINE, read, unmasked_handlers  # noqa: E402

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

# --- the tree ------------------------------------------------------------------------------
live = read()
baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
ceiling = baseline["unmasked_object_readers_ceiling"]
check(live["unmasked_readers"] <= ceiling, f"{live['unmasked_readers']} raw readers, above the ceiling of {ceiling}")
check(ceiling > 0, "a zero ceiling means R16 is met; record it there rather than here")
check(baseline["provenance"]["recorded_at"], "the baseline is dated")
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
