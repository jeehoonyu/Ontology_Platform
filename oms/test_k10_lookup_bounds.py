"""Three routes that read one row per use now read it once (K10 of GOAL_CONTINUOUS.md).

* `GET /domains/sentinel/summary` counted each of its ten object types with its own statement;
  the counts now come from one grouped statement.
* `GET /ui-state/pipeline/{graph_id}/nodes/{node_id}/details` and
  `PATCH /pipeline-builder/graphs/{graph_id}/nodes/{node_id}` validate and run the graph twice
  each, and every pass read each input dataset, each output object type and its profile again.
  `session_pins.get` keeps those rows for the request; a missing profile is remembered as missing.
* `POST /project/import` read each snapshot row's id with its own statement before upserting it:
  94 runs of one statement for 94 outbox events. Each table's existing ids are now read 500 at a
  time before its rows are upserted.

Every case runs the old and the new path on the same data and compares what they answer.

Run from the repository root:  python oms/test_k10_lookup_bounds.py
"""
import copy
import os
import sys
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'k10_lookup_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient  # noqa: E402
from app import domain_sentinel, models, session_pins, system_hardening  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from request_cost import counting, normalize  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=None):
    good = response.status_code == expect if expect else 200 <= response.status_code < 300
    check(good, label, f"{response.status_code} {response.text[:300]}")
    return response.json() if response.content else {}


def shape_counts(statements):
    shapes = {}
    for statement in statements:
        shape = normalize(statement)
        shapes[shape] = shapes.get(shape, 0) + 1
    return shapes


def reads_of(statements, table):
    return max([count for shape, count in shape_counts(statements).items() if f"FROM {table}" in shape] or [0])


def worst(statements):
    return max(shape_counts(statements).values() or [0])


# ================================================================ sentinel summary
with SessionLocal() as db:
    for object_type_id in domain_sentinel.SENTINEL_OBJECT_TYPES:
        if db.get(models.ObjectType, object_type_id) is None:
            db.add(models.ObjectType(id=object_type_id, project_id="default", display_name=object_type_id,
                                     description="", properties={}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"sn_{type_index}_{index}", "project_id": "default" if index % 4 else "other",
         "object_type_id": object_type_id, "properties": {"status": "OPEN" if index % 2 else "CLOSED", "title": "t"},
         "lineage": {}, "created_at": 1, "updated_at": 1, "is_active": index % 5 != 0}
        for type_index, object_type_id in enumerate(domain_sentinel.SENTINEL_OBJECT_TYPES[:-1])
        for index in range(type_index * 3 + 1)
    ])
    db.commit()


def per_type_counts(db, projects):
    """The summary's counts as they were read: one count per type."""
    counts = {}
    for object_type_id in domain_sentinel.SENTINEL_OBJECT_TYPES:
        query = db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == object_type_id)
        if projects is not None:
            query = query.filter(models.ObjectInstance.project_id.in_(projects))
        counts[object_type_id] = query.count()
    return counts


for projects in (None, {"default"}, {"other"}, {"default", "other"}, set()):
    with SessionLocal() as db:
        with counting(engine) as statements:
            summary = domain_sentinel.sentinel_summary(db, projects=projects)
        expected = per_type_counts(db, projects)
    check(summary["object_counts"] == expected, f"sentinel counts for {projects}", (summary["object_counts"], expected))
    check(list(summary["object_counts"]) == list(domain_sentinel.SENTINEL_OBJECT_TYPES),
          "every type is listed, in order, with zero for none")
    check(sum(1 for statement in statements if "count(" in normalize(statement)) == 1,
          f"sentinel counts for {projects} in one statement", len(statements))
with counting(engine) as statements:
    route = ok(client.get("/domains/sentinel/summary"), "sentinel summary route")
check(route["object_counts"]["sentinel_report"] == 0 and route["object_counts"]["sentinel_decision"] == 25,
      "the route counts what the function counts", route["object_counts"])
sentinel_after = worst(statements)
check(sentinel_after <= 6, "the sentinel summary repeats no statement over the ceiling", sentinel_after)


# ================================================================ pipeline node details
INPUTS = 6
for index in range(INPUTS):
    ok(client.post("/data-assets", json={
        "id": f"src_{index}", "project_id": "default", "display_name": f"Source {index}", "kind": "dataset",
        "asset_schema": {}, "records": [{"asset_id": f"A-{index}-{row}", "risk": row / 10} for row in range(5)]}),
       f"source {index}")
ok(client.post("/object-types", json={"id": "pipe_asset", "project_id": "default", "display_name": "Pipe asset",
                                       "description": "", "properties": {"assetId": {"type": "string"},
                                                                         "risk": {"type": "number"}}}), "output type")
nodes = []
edges = []
for index in range(INPUTS):
    nodes.append({"id": f"in_{index}", "type": "input_dataset", "label": f"In {index}", "config": {"asset_id": f"src_{index}"}})
    nodes.append({"id": f"keep_{index}", "type": "filter", "label": f"Keep {index}",
                  "config": {"field": "risk", "operator": "gte", "value": 0.2}})
    if index == 4:
        nodes.append({"id": f"out_{index}", "type": "ontology_output", "label": f"Out {index}", "config": {
            "object_type_id": "pipe_asset", "primary_key": "asset_id",
            "property_mapping": {"asset_id": "assetId", "risk": "risk"}}})
    else:
        nodes.append({"id": f"out_{index}", "type": "dataset_output", "label": f"Out {index}",
                      "config": {"asset_id": f"curated_{index}"}})
    edges.append({"id": f"e_in_{index}", "source": f"in_{index}", "target": f"keep_{index}"})
    edges.append({"id": f"e_out_{index}", "source": f"keep_{index}", "target": f"out_{index}"})
ok(client.post("/pipeline-builder/graphs", json={"id": "wide", "project_id": "default", "display_name": "Wide",
                                                  "nodes": nodes, "edges": edges}), "wide graph")

_shipped_get = session_pins.get


def _plain_get(db, model, ident, *, remember_missing=False):
    return None if ident is None else db.get(model, ident)


_shipped_prefetch = session_pins.prefetch


def node_route(method, path, body, *, old):
    session_pins.get = _plain_get if old else _shipped_get
    session_pins.prefetch = (lambda db, model, idents: None) if old else _shipped_prefetch
    try:
        with counting(engine) as statements:
            response = client.request(method, path, json=body)
    finally:
        session_pins.get = _shipped_get
        session_pins.prefetch = _shipped_prefetch
    return ok(response, f"{method} {path} ({'old' if old else 'new'})"), list(statements)


def volatile_free(value):
    if isinstance(value, dict):
        return {key: volatile_free(item) for key, item in value.items()
                if key not in {"updated_at", "created_at", "generated_at", "duration_ms", "elapsed_ms", "run_id", "id"}
                or not isinstance(item, (int, float, str))}
    if isinstance(value, list):
        return [volatile_free(item) for item in value]
    return value


node_results = {}
for method, path, body in (
    ("GET", "/ui-state/pipeline/wide/nodes/keep_2/details", None),
    ("GET", "/ui-state/pipeline/wide/nodes/out_4/details", None),
    ("PATCH", "/pipeline-builder/graphs/wide/nodes/keep_3",
     {"label": "Keep 3", "config": {"field": "risk", "operator": "gte", "value": 0.3}, "actor": "test"}),
):
    old_body, old_statements = node_route(method, path, body, old=True)
    if method == "PATCH":
        # Put the node back, so the new path makes the same change from the same graph.
        node_route("PATCH", path, {"label": "Keep 3", "config": {"field": "risk", "operator": "gte", "value": 0.2},
                                   "actor": "test"}, old=False)
    new_body, new_statements = node_route(method, path, body, old=False)
    check(volatile_free(new_body) == volatile_free(old_body), f"{path}: the same answer with rows pinned")
    for table in ("data_assets", "object_types", "object_type_profiles"):
        check(reads_of(old_statements, table) >= (2 * INPUTS if table == "data_assets" else 2),
              f"{path}: the old path read {table} per node and pass",
              reads_of(old_statements, table))
        check(reads_of(new_statements, table) <= 2, f"{path}: {table} read at most twice",
              reads_of(new_statements, table))
    check(worst(new_statements) <= 6, f"{path}: no shape over the K10 ceiling",
          sorted(shape_counts(new_statements).items(), key=lambda kv: -kv[1])[:1])
    node_results[f"{method} {path.split('/nodes/')[0].split('/wide')[0]}"] = (worst(old_statements), worst(new_statements))


# ================================================================ project import
EXPORTED = None


def snapshot_with(events, objects):
    """The project as exported once, before any import here, with these outbox events and objects."""
    global EXPORTED
    if EXPORTED is None:
        exported = ok(client.get("/project/export", params={"project_id": "default"}), "export default")
        EXPORTED = copy.deepcopy(exported.get("snapshot", exported))
    snapshot = copy.deepcopy(EXPORTED)
    snapshot["event_outbox"] = events
    snapshot["object_instances"] = objects
    return sealed(snapshot)


def sealed(snapshot):
    """Recompute the self-computed integrity manifest after editing a snapshot."""
    counts = {key: len(value) for key, value in snapshot.items() if isinstance(value, list) and key != "rebind_required"}
    snapshot["integrity"] = {"algorithm": "sha256", "checksum": system_hardening._snapshot_checksum(snapshot),
                             "counts": counts, "resource_count": sum(counts.values())}
    return snapshot


EVENTS = 120
events = [{"id": f"evt_{index:04d}", "project_id": "default", "topic": "ontology", "event_type": "object.updated",
           "aggregate_type": "object", "aggregate_id": f"o_{index}", "actor": "test", "idempotency_key": f"k10_{index}", "payload": {"n": index}, "headers": {},
           "status": "PUBLISHED", "attempts": 1, "max_attempts": 5} for index in range(EVENTS)]
objects = [{"id": f"imp_{index:04d}", "project_id": "default", "object_type_id": "pipe_asset",
            "properties": {"assetId": f"imp_{index}", "risk": index / 100}, "lineage": {}}
           for index in range(EVENTS)]

shipped_prefetched = system_hardening._prefetched


def row_by_row(db, model_cls, rows):
    """The import as it was: each row's id read by `_upsert_model` itself."""
    return iter(list(rows or []))


def import_state():
    with SessionLocal() as db:
        outbox = sorted((row.id, row.status, row.attempts, repr(row.payload)) for row in
                        db.query(system_hardening.event_outbox.EventOutbox).filter(
                            system_hardening.event_outbox.EventOutbox.id.like("evt_%")))
        instances = sorted((row.id, repr(row.properties)) for row in
                           db.query(models.ObjectInstance).filter(models.ObjectInstance.id.like("imp_%")))
    return outbox, instances


def clear_imported():
    with SessionLocal() as db:
        db.query(system_hardening.event_outbox.EventOutbox).filter(
            system_hardening.event_outbox.EventOutbox.id.like("evt_%")).delete(synchronize_session=False)
        db.query(models.ObjectInstance).filter(models.ObjectInstance.id.like("imp_%")).delete(synchronize_session=False)
        db.commit()


# One import first, so the rows an import itself creates exist before either measured run.
ok(client.post("/project/import", json={"project_id": "default", "mode": "merge",
                                        "snapshot": snapshot_with(copy.deepcopy(events), copy.deepcopy(objects))}),
   "warm-up import")
import_results = {}
for label, prepare in (("into an empty project", lambda: None),
                       ("over rows that exist", lambda: None)):
    measured = {}
    for name, prefetch in (("old", row_by_row), ("new", shipped_prefetched)):
        if label == "into an empty project":
            clear_imported()
        snapshot = snapshot_with(copy.deepcopy(events), copy.deepcopy(objects))
        if label == "over rows that exist":
            for row in snapshot["event_outbox"][::2]:
                row["status"] = "RETRY"
            for row in snapshot["object_instances"][::3]:
                row["properties"] = {**row["properties"], "risk": 1.0}
            sealed(snapshot)
        system_hardening._prefetched = prefetch
        try:
            with counting(engine) as statements:
                response = client.post("/project/import", json={"project_id": "default", "mode": "merge",
                                                                 "snapshot": snapshot})
        finally:
            system_hardening._prefetched = shipped_prefetched
        result = ok(response, f"import {label} ({name})")
        measured[name] = (result.get("counts") or result.get("result") or {}, import_state(),
                          reads_of(statements, "event_outbox"), reads_of(statements, "object_instances"),
                          worst(statements))
        if label == "over rows that exist" and name == "old":
            # Undo the old run's changes so the new run starts from the same rows.
            client.post("/project/import", json={"project_id": "default", "mode": "merge",
                                                 "snapshot": snapshot_with(copy.deepcopy(events), copy.deepcopy(objects))})
    check(measured["new"][0] == measured["old"][0], f"import {label}: the same created and updated counts",
          (measured["old"][0], measured["new"][0]))
    check(measured["new"][1] == measured["old"][1], f"import {label}: the same rows afterwards")
    check(measured["old"][2] >= EVENTS and measured["old"][3] >= EVENTS,
          f"import {label}: the old path read each row's id", measured["old"][2:4])
    check(measured["new"][2] <= 2 and measured["new"][3] <= 2,
          f"import {label}: each table's ids read 500 at a time", measured["new"][2:4])
    import_results[label] = (measured["old"][4], measured["new"][4])

# The same new id twice in one table: the import's session does not autoflush, so the per-row
# read never found the first copy either. Both paths add it twice and refuse the import whole.
clear_imported()
doubled = copy.deepcopy(objects) + [{"id": "imp_0003", "project_id": "default", "object_type_id": "pipe_asset",
                                     "properties": {"assetId": "imp_3", "risk": 0.99}, "lineage": {}}]
refusals = {}
for name, prefetch in (("old", row_by_row), ("new", shipped_prefetched)):
    system_hardening._prefetched = prefetch
    try:
        response = client.post("/project/import", json={"project_id": "default", "mode": "merge",
                                                         "snapshot": snapshot_with(copy.deepcopy(events), copy.deepcopy(doubled))})
    finally:
        system_hardening._prefetched = shipped_prefetched
    refusals[name] = (response.status_code, response.json().get("detail"), import_state())
check(refusals["new"] == refusals["old"] and refusals["new"][0] == 409, "a repeated id is refused as before",
      (refusals["old"][:2], refusals["new"][:2]))

print(f"  GET /domains/sentinel/summary: worst repeat 10 -> {sentinel_after}")
for route, (old, new) in node_results.items():
    print(f"  {route} node route: worst repeat {old} -> {new}")
for label, (old, new) in import_results.items():
    print(f"  POST /project/import {label}: worst repeat {old} -> {new}")
print(f"K10 lookup bounds verified: {passed} checks passed.")
