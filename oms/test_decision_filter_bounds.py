"""A filtered decision evaluation reads its scope in batches and keeps only what it scores.

`POST /decision/evaluate` with filters loaded every object of the type as a full entity,
filtered them in Python and kept every match, though it scores only the first `limit`.
It now reads the scope in batches by id, keeps the first `limit` matches and counts the
rest, so `objects_in_scope` and the objects scored are the same. Measured as the
high-water mark of the session's identity map, and checked against the old filter worked
out here.

Run from the repository root:  python oms/test_decision_filter_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'decision_filter_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 220
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False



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


from app import decision_intelligence  # noqa: E402

decision_intelligence.EVALUATE_BATCH_SIZE = 200
assets = {f"a_{index:05d}": {"n": index, "band": index % 3, "zone": "north" if index % 7 == 0 else "south"}
          for index in range(CORPUS)}
inactive = {f"a_{index:05d}" for index in range(0, CORPUS, 11)}
linked = {f"a_{index:05d}" for index in range(0, CORPUS, 5)}

with SessionLocal() as db:
    db.add(models.ObjectType(id="asset", project_id="default", display_name="asset", description="",
                             properties={}, created_at=0, updated_at=0))
    db.add(models.LinkType(id="feeds", project_id="default", display_name="feeds", description="",
                           source_object_type_id="asset", target_object_type_id="asset", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": "asset", "properties": props,
         "lineage": {}, "created_at": 1, "updated_at": 1, "is_active": object_id not in inactive}
        for object_id, props in assets.items()
    ])
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": f"feeds_{object_id}", "project_id": "default", "link_type_id": "feeds", "source_object_id": object_id,
         "target_object_id": "a_00001", "properties": {}, "created_at": 1}
        for object_id in sorted(linked)
    ])
    db.commit()


def old_scope(filters, limit, include_inactive=False, object_ids=None):
    """The old filter: every object of the type in id order, every match kept."""
    matches = []
    for object_id in sorted(assets):
        if not include_inactive and object_id in inactive:
            continue
        if object_ids and object_id not in object_ids:
            continue
        props = assets[object_id]
        if isinstance(filters, dict):
            ok = True
            for field, expected in filters.items():
                value = props.get(field.split(".", 1)[1])
                if isinstance(expected, dict):
                    ok = ok and all({"gte": value >= v, "lt": value < v, "eq": value == v}[op] for op, v in expected.items())
                else:
                    ok = ok and value == expected
        else:
            ok = object_id in linked
        if ok:
            matches.append(object_id)
    return matches[:limit], len(matches)


CASES = [
    ({"properties.band": 1}, 50, {}),
    ({"properties.n": {"gte": 1000, "lt": 1400}, "properties.zone": "south"}, 100, {}),
    ({"properties.band": 2}, 5000, {"include_inactive": True}),
    ({"properties.band": 0}, 0, {}),  # a limit of 0 reads as the default 100
    ({"properties.zone": "nowhere"}, 10, {}),
    ([{"op": "link_count", "link_type_id": "feeds", "direction": "outgoing", "compare": "gte", "value": 1}], 30, {}),
    ({"properties.band": 1}, 20, {"object_ids": [f"a_{index:05d}" for index in range(0, 600, 2)]}),
]
for filters, limit, extra in CASES:
    label = f"{filters} limit {limit} {sorted(extra)}"
    limit_used = limit or 100
    body = decision_intelligence.DecisionEvaluateRequest(project_id="default", object_type_id="asset", filters=filters,
                                                         limit=limit, **extra)
    with SessionLocal() as db, IdentityMapWatch() as watch:
        rows, total, scan_limit = decision_intelligence._scoped_rows(db, body)
        got = [row.id for row in rows]
    expected_rows, expected_total = old_scope(filters, limit_used, extra.get("include_inactive", False),
                                              set(extra.get("object_ids") or []))
    bound = CEILING + len(expected_rows)
    check(watch.peak <= bound, f"{label}: held a batch and the kept rows, at most {bound}", watch.peak)
    check(got == expected_rows, f"{label}: scores the same objects as the old filter", got[:5])
    check(total == expected_total, f"{label}: counts the same scope", (total, expected_total))
    check(scan_limit == limit_used, f"{label}: reports its scan limit", scan_limit)

with IdentityMapWatch() as watch:
    response = client.post("/decision/evaluate", json={"object_type_id": "asset", "project_id": "default",
                                                       "filters": {"properties.band": 1}, "limit": 40,
                                                       "persist_run": False})
check(response.status_code == 200, "the route answers", response.text[:300])
check(response.json()["scope"]["objects_in_scope"] == old_scope({"properties.band": 1}, 40)[1],
      "the route reports the whole filtered scope", response.json()["scope"]["objects_in_scope"])
check(watch.peak <= CEILING + 40, "the route held a batch and the scored rows", watch.peak)

print(f"Decision filter bounds verified: {passed} checks passed.")
