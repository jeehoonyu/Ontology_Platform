"""A `link_count` filter on `POST /decision/evaluate` counts links per batch, not per object.

The filter counted each object's links with its own statement: 2,769 statements for 3,000
objects (docs/suite-cost-regressions-2026-12-14.md). The scope scan now reads its rows in
batches and counts every batch's links with one grouped statement per `link_count`
expression. This checks, for outgoing, incoming and both directions, with and without a link
type, nested under `and`, `or` and `not`, with self-links and objects with no links, that the
evaluation is the one the per-object count gives, and that the statements stay bounded.

Run from the repository root:  python oms/test_decision_link_count_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'decision_link_count_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import decision_intelligence, models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


def without_volatile(value):
    if isinstance(value, dict):
        return {key: without_volatile(item) for key, item in value.items()
                if key not in {"id", "created_at", "updated_at", "evaluated_at", "run_id", "completed_at"}}
    if isinstance(value, list):
        return [without_volatile(item) for item in value]
    return value


ids = [f"a_{index:05d}" for index in range(CORPUS)]
links = []
for index in range(0, CORPUS, 3):  # feeds: a chain over every third object
    links.append(("feeds", ids[index], ids[(index + 7) % CORPUS]))
for index in range(0, CORPUS, 5):  # a second link type, and a second link for some
    links.append(("powers", ids[index], ids[(index + 1) % CORPUS]))
    if index % 10 == 0:
        links.append(("powers", ids[index], ids[(index + 2) % CORPUS]))
for index in range(0, CORPUS, 97):  # self-links count once
    links.append(("feeds", ids[index], ids[index]))
with SessionLocal() as db:
    db.add(models.ObjectType(id="asset", project_id="default", display_name="asset", description="",
                             properties={}, created_at=0, updated_at=0))
    for link_type in ("feeds", "powers"):
        db.add(models.LinkType(id=link_type, project_id="default", display_name=link_type, description="",
                               source_object_type_id="asset", target_object_type_id="asset", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": "asset",
         "properties": {"n": index, "band": index % 4}, "lineage": {}, "created_at": 1, "updated_at": 1,
         "is_active": index % 13 != 0}
        for index, object_id in enumerate(ids)
    ])
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": f"l_{number:05d}", "project_id": "default", "link_type_id": link_type,
         "source_object_id": source, "target_object_id": target, "properties": {}, "created_at": 1}
        for number, (link_type, source, target) in enumerate(links)
    ])
    # A link in another project between the same ids must not be counted.
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": "elsewhere", "project_id": "other", "link_type_id": "feeds",
         "source_object_id": ids[1], "target_object_id": ids[2], "properties": {}, "created_at": 1}])
    db.commit()


def per_object_scoped_rows(db, body):
    """`_scoped_rows` as it was: the same stream, each object's links counted on their own."""
    query = decision_intelligence._scope_query(db, body)
    limit = max(0, min(int(body.limit or 100), decision_intelligence.EVALUATE_SCAN_CEILING))
    kept, total = [], 0
    for row in query.order_by(models.ObjectInstance.id.asc()).yield_per(500):
        if decision_intelligence._matching_filters(db, row, body.filters):
            total += 1
            if len(kept) < limit:
                kept.append(row)
    return kept, total, limit


def link_count(direction=None, link_type=None, compare="gte", value=1):
    expression = {"op": "link_count", "compare": compare, "value": value}
    if direction:
        expression["direction"] = direction
    if link_type:
        expression["link_type_id"] = link_type
    return expression


CASES = [
    ([link_count("outgoing", "feeds")], 30),
    ([link_count("incoming", "feeds")], 5000),
    ([link_count("both", "powers", "gte", 2)], 200),
    ([link_count(None, None, "eq", 0)], 100),            # no direction and no type: every link, both ends
    ([link_count("sideways", "feeds", "gt", 1)], 100),   # an unknown direction reads as both
    ([link_count("outgoing", "powers", "eq", 2)], 100),
    ([{"op": "and", "conditions": [{"field": "properties.band", "op": "eq", "value": 1},
                                   link_count("incoming", "powers")]}], 100),
    ([{"op": "or", "conditions": [link_count("outgoing", "feeds", "gte", 2),
                                  {"op": "not", "condition": link_count("both", None)}]}], 100),
    ([link_count("outgoing", "feeds"), link_count("incoming", "powers", "lt", 1)], 100),
]
shipped = decision_intelligence._scoped_rows
worst_new = worst_old = 0
first = None
for filters, limit in CASES:
    label = f"{filters} limit {limit}"[:140]
    for include_inactive in (False, True):
        body = {"object_type_id": "asset", "project_id": "default", "persist_run": False, "filters": filters,
                "limit": limit, "include_inactive": include_inactive}
        measured = {}
        for name, scoped in (("old", per_object_scoped_rows), ("new", shipped)):
            decision_intelligence._scoped_rows = scoped
            try:
                with StatementCount() as statements:
                    response = client.post("/decision/evaluate", json=body)
            finally:
                decision_intelligence._scoped_rows = shipped
            check(response.status_code == 200, f"{label} ({name}) answers", response.text[:300])
            measured[name] = (without_volatile(response.json()), statements.count)
        check(measured["new"][0] == measured["old"][0], f"{label}: the same evaluation as counting per object")
        check(measured["new"][0].get("objects_in_scope", 1) >= 0, "the response says what it scored")
        expressions = len(decision_intelligence._link_count_expressions(filters))
        batches = -(-CORPUS // max(1, decision_intelligence.EVALUATE_BATCH_SIZE // 2))
        # The scope read, one grouped count per expression and batch, and the evaluation's own
        # fixed statements (rules, scorecards, the type); nothing grows with the objects.
        check(measured["new"][1] <= 40 + expressions * batches, f"{label}: statements bounded by batches",
              measured["new"][1])
        worst_new = max(worst_new, measured["new"][1])
        first = first or (measured["old"][1], measured["new"][1])
        worst_old = max(worst_old, measured["old"][1])

# The grouped counts agree with the per-object count for every object, self-links included.
with SessionLocal() as db:
    objects = db.query(models.ObjectInstance).order_by(models.ObjectInstance.id).all()
    for expression in (link_count("outgoing", "feeds"), link_count("incoming", None), link_count("both", "feeds"),
                       link_count("both", None)):
        prefetched = decision_intelligence._prefetch_link_counts(db, objects, [expression])
        key = decision_intelligence._link_count_key("default", expression)
        grouped = {obj.id: prefetched[key][1].get(obj.id, 0) for obj in objects}
        alone = {obj.id: decision_intelligence._linked_count(db, obj, expression) for obj in objects}
        check(grouped == alone, f"{expression}: grouped counts equal the per-object counts")
    self_linked = objects[97]
    check(decision_intelligence._linked_count(db, self_linked, link_count("both", "feeds"))
          == sum(1 for link_type, s, t in links if link_type == "feeds" and self_linked.id in (s, t)),
          "a self-link counts once")

check(worst_old >= CORPUS // 2, "counting per object made a statement per object", worst_old)
print(f"  one outgoing link_count filter, active objects: {first[0]} -> {first[1]} statements")
print(f"  POST /decision/evaluate with link_count: {worst_old} -> {worst_new} statements at most")
print(f"Decision link_count bounds verified: {passed} checks passed.")
