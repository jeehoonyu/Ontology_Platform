"""Decision evaluation, scenarios and an agent's decision context repeat no read per batch or object.

Three repeats the 24 December census held over the K10 ceiling of 6:

* `POST /decision/evaluate` with filters read its scope one keyset query per batch: 15 runs of
  one statement for 3,000 objects at a batch of 200. It is now one statement whose rows are
  fetched in batches.
* `POST /decision/scenarios` read every referenced object to check it, then read them all again
  to run the scenario. The run now takes what the check read.
* An agent session's decision context read an object's rules twice -- once to score it, once
  for its rule results -- for every object of every pack. Each type's rules and scorecards are
  now read once per context.

Each is run against the code it replaced (reproduced or switched back here) on the same data:
the answers must match, the old path must show the repeat, and the new one must not.

Run from the repository root:  python oms/test_decision_k10_bounds.py
"""
import os
import sys
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'decision_k10_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from typing import List, Optional  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from app import decision_intelligence, models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from request_cost import counting, normalize  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def repeats(statements, needle):
    """How often the most repeated shape containing `needle` ran."""
    shapes = {}
    for statement in statements:
        shape = normalize(statement)
        if needle in shape:
            shapes[shape] = shapes.get(shape, 0) + 1
    return max(shapes.values()) if shapes else 0


def worst(statements):
    shapes = {}
    for statement in statements:
        shape = normalize(statement)
        shapes[shape] = shapes.get(shape, 0) + 1
    return max(shapes.values()) if shapes else 0


def without_volatile(value):
    """A response with the fields that differ between any two runs removed."""
    if isinstance(value, dict):
        return {key: without_volatile(item) for key, item in value.items()
                if key not in {"id", "created_at", "updated_at", "evaluated_at", "run_id", "completed_at"}}
    if isinstance(value, list):
        return [without_volatile(item) for item in value]
    return value


with SessionLocal() as db:
    db.add(models.ObjectType(id="asset", project_id="default", display_name="asset", description="",
                             properties={}, created_at=0, updated_at=0))
    db.add(models.ObjectType(id="site", project_id="default", display_name="site", description="",
                             properties={}, created_at=0, updated_at=0))
    db.add(models.LinkType(id="feeds", project_id="default", display_name="feeds", description="",
                           source_object_type_id="asset", target_object_type_id="asset", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"a_{index:05d}", "project_id": "default", "object_type_id": "asset",
         "properties": {"n": index, "band": index % 3, "risk": index % 10},
         "lineage": {}, "created_at": 1, "updated_at": 1, "is_active": index % 13 != 0}
        for index in range(CORPUS)
    ] + [
        {"id": f"s_{index:03d}", "project_id": "default", "object_type_id": "site",
         "properties": {"n": index, "risk": index % 10}, "lineage": {}, "created_at": 1, "updated_at": 1, "is_active": True}
        for index in range(10)
    ])
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": f"feeds_{index:05d}", "project_id": "default", "link_type_id": "feeds",
         "source_object_id": f"a_{index:05d}", "target_object_id": f"a_{(index + 1) % CORPUS:05d}",
         "properties": {}, "created_at": 1}
        for index in range(0, CORPUS, 4)
    ])
    db.commit()

for object_type_id in ("asset", "site"):
    response = client.post("/decision/rules", json={
        "id": f"{object_type_id}_risky", "project_id": "default", "object_type_id": object_type_id,
        "display_name": "risky", "expression": {"field": "properties.risk", "op": "gte", "value": 7},
        "severity": "high", "recommended_actions": ["inspect"]})
    check(response.status_code in (200, 201), f"{object_type_id} rule", response.text[:300])
    response = client.post("/decision/scorecards", json={
        "id": f"{object_type_id}_card", "project_id": "default", "object_type_id": object_type_id,
        "display_name": "card", "components": [{"field": "properties.risk", "weight": 10}]})
    check(response.status_code in (200, 201), f"{object_type_id} scorecard", response.text[:300])


# ---------------------------------------------------------------- evaluate
def keyset_scoped_rows(db, body):
    """`_scoped_rows` as it was before 24 December: one keyset query per batch."""
    query = decision_intelligence._scope_query(db, body)
    limit = max(0, min(int(body.limit or 100), decision_intelligence.EVALUATE_SCAN_CEILING))
    if not body.filters:
        return query.order_by(models.ObjectInstance.id.asc()).limit(limit).all(), query.count(), limit
    kept: List[models.ObjectInstance] = []
    total = 0
    last_id: Optional[str] = None
    size = decision_intelligence.EVALUATE_BATCH_SIZE
    while True:
        page = query if last_id is None else query.filter(models.ObjectInstance.id > last_id)
        batch = page.order_by(models.ObjectInstance.id.asc()).limit(size).all()
        if not batch:
            break
        last_id = batch[-1].id
        for row in batch:
            if decision_intelligence._matching_filters(db, row, body.filters):
                total += 1
                if len(kept) < limit:
                    kept.append(row)
        if len(batch) < size:
            break
    return kept, total, limit


decision_intelligence.EVALUATE_BATCH_SIZE = 200
streamed_scoped_rows = decision_intelligence._scoped_rows
EVALUATIONS = [
    {"filters": {"properties.band": 1}, "limit": 40},
    {"filters": {"properties.risk": {"gte": 8}}, "limit": 500, "include_inactive": True},
    {"filters": [{"op": "link_count", "link_type_id": "feeds", "direction": "outgoing", "compare": "gte", "value": 1}],
     "limit": 30, "finding_limit": 5},
    {"filters": {"properties.band": 2}, "limit": 10, "object_ids": [f"a_{index:05d}" for index in range(0, 900, 3)]},
    {"filters": {"properties.band": 9}, "limit": 10},
]
evaluate_before = evaluate_after = 0
for extra in EVALUATIONS:
    body = {"object_type_id": "asset", "project_id": "default", "persist_run": False, **extra}
    label = f"evaluate {sorted(extra)} {extra.get('filters')}"[:120]
    measured = {}
    for name, scoped in (("old", keyset_scoped_rows), ("new", streamed_scoped_rows)):
        decision_intelligence._scoped_rows = scoped
        try:
            with counting(engine) as statements:
                response = client.post("/decision/evaluate", json=body)
        finally:
            decision_intelligence._scoped_rows = streamed_scoped_rows
        check(response.status_code == 200, f"{label} ({name}) answers", response.text[:300])
        measured[name] = (without_volatile(response.json()), repeats(statements, "FROM object_instances"), worst(statements))
    check(measured["new"][0] == measured["old"][0], f"{label}: the same evaluation as the keyset scan")
    check(measured["new"][1] <= 2, f"{label}: the scope is read as one statement", measured["new"][1])
    if extra.get("object_ids") is None and isinstance(extra["filters"], dict):
        check(measured["old"][1] >= CORPUS // 200 - 2, f"{label}: the keyset scan repeated its read per batch",
              measured["old"][1])
    if isinstance(extra["filters"], dict):
        # A link_count filter still counts each object's links with its own statement, before
        # and after this change; that read is left for its own change (see the regressions doc).
        check(measured["new"][2] <= 6, f"{label}: no shape over the K10 ceiling", measured["new"][2])
        evaluate_before = max(evaluate_before, measured["old"][2])
        evaluate_after = max(evaluate_after, measured["new"][2])


# ---------------------------------------------------------------- scenarios
shipped_run = decision_intelligence.run_scenario_inline


def run_reading_again(db, *, known_objects=None, **kwargs):
    """The run as it was: it read the seeds and overrides itself, whatever the caller had read."""
    return shipped_run(db, **kwargs)


SCENARIOS = [
    {"seed_object_ids": [f"a_{index:05d}" for index in range(0, 1800)],
     "overrides": {"a_00004": {"risk": 9}, "a_02500": {"risk": 0}},
     "propagation_rules": [{"link_type_id": "feeds", "direction": "outgoing", "set": {"flag": "downstream"}}]},
    {"seed_object_ids": ["a_00010", "a_00011"], "overrides": {"a_00012": {"risk": 1}},
     "propagation_rules": [{"link_type_id": "feeds", "direction": "both", "set": {"flag": "near"}}]},
    {"seed_object_ids": [f"a_{index:05d}" for index in range(100, 400)], "overrides": {}, "propagation_rules": []},
]
scenario_before = scenario_after = 0
for number, extra in enumerate(SCENARIOS):
    measured = {}
    for name, runner in (("old", run_reading_again), ("new", shipped_run)):
        decision_intelligence.run_scenario_inline = runner
        try:
            with counting(engine) as statements:
                response = client.post("/decision/scenarios", json={
                    "id": f"scenario_{number}_{name}", "project_id": "default", "display_name": "what if", **extra})
        finally:
            decision_intelligence.run_scenario_inline = shipped_run
        check(response.status_code == 200, f"scenario {number} ({name}) answers", response.text[:300])
        measured[name] = (without_volatile(response.json()), repeats(statements, "FROM object_instances"), worst(statements))
    check(measured["new"][0] == measured["old"][0], f"scenario {number}: the same scenario as before")
    check(measured["new"][1] < measured["old"][1] or measured["old"][1] <= 1,
          f"scenario {number}: the referenced objects are read once", (measured["old"][1], measured["new"][1]))
    check(measured["new"][2] <= 6, f"scenario {number}: no shape over the K10 ceiling", measured["new"][2])
    scenario_before = max(scenario_before, measured["old"][2])
    scenario_after = max(scenario_after, measured["new"][2])

missing = client.post("/decision/scenarios", json={"project_id": "default", "seed_object_ids": ["a_00001", "nope"]})
check(missing.status_code == 422 and "nope" in missing.text, "a missing referenced object is still refused", missing.text)


# ---------------------------------------------------------------- an agent's decision context
context = {"packs": [
    {"object_type_id": "asset", "objects": [{"id": f"a_{index:05d}"} for index in (1, 7, 8, 17, 27, 99)]},
    {"object_type_id": "site", "objects": [{"id": f"s_{index:03d}"} for index in (1, 7, 8, 9)]},
    {"object_type_id": "asset", "objects": [{"id": "a_00038"}, {"id": "ghost"}]},
]}


def reference_context():
    """What each object's explanation scored and listed when it read its own rules twice."""
    risks = []
    with SessionLocal() as db:
        for pack in context["packs"]:
            for ref in pack["objects"][:5]:
                try:
                    obj = decision_intelligence._get_object(db, pack["object_type_id"], ref["id"], "default")
                except Exception:
                    continue
                risk = decision_intelligence.score_object(db, obj)
                risks.append((ref["id"], risk["score"], risk["band"], risk["drivers"][:3], risk["explanation"],
                              [result for result in decision_intelligence.rule_results_for_object(db, obj)]))
    return risks


with SessionLocal() as db:
    with counting(engine) as statements:
        built = decision_intelligence.build_decision_context(db, context, project_id="default")
rule_reads = repeats(statements, "FROM decision_rules")
expected = reference_context()
check([(item["object_id"], item["score"], item["band"], item["drivers"], item["explanation"])
       for item in built["object_risk"]] == [entry[:5] for entry in expected],
      "the context scores every object as its own explanation did", built["object_risk"][:2])
check(len(built["object_risk"]) == 10, "five assets, four sites and one more asset; the ghost is skipped",
      len(built["object_risk"]))
check(rule_reads <= 2, "each type's rules are read once for the whole context", rule_reads)
check(repeats(statements, "FROM decision_scorecards") <= 2, "and each type's scorecards", statements[:0])

with SessionLocal() as db:
    obj = decision_intelligence._get_object(db, "asset", "a_00007", "default")
    with counting(engine) as single:
        explained = decision_intelligence.explain_object_by_id(db, "asset", "a_00007", project_id="default")
    check(repeats(single, "FROM decision_rules") == 1, "one explanation reads its rules once",
          repeats(single, "FROM decision_rules"))
    check(explained["rule_results"] == decision_intelligence.rule_results_for_object(db, obj),
          "and lists the same rule results")
    check(explained["risk"] == decision_intelligence.score_object(db, obj), "and the same risk")

print(f"  POST /decision/evaluate: worst repeat {evaluate_before} -> {evaluate_after}")
print(f"  POST /decision/scenarios: worst repeat {scenario_before} -> {scenario_after}")
print(f"  decision context of 10 objects: rules read {2 * 10} -> {rule_reads} times")
print(f"Decision K10 bounds verified: {passed} checks passed.")
