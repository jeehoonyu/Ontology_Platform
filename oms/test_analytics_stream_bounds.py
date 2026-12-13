"""Fusion formulas and a product's upstream datasets read objects without loading the type.

A Fusion `=COUNT(type)` loaded every object of the type to take the list's length, and
`=SUM`, `=AVG`, `=MIN` and `=MAX` loaded every object as a full entity. A product's
upstream inputs loaded every object of an output type to read its source dataset. COUNT is
now a SQL count; the others read only the columns they use, in batches. Measured as the
high-water mark of the session's identity map, which does not vary with the host.

Run from the repository root:  python oms/test_analytics_stream_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'analytics_stream_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import analytics, marketplace_ops, models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402,F401  (creates every table)

CORPUS = 3_000
CEILING = 100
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


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"rank": {"type": "number"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump",
        "properties": {"rank": index, "label": "x"}, "source_asset_id": f"ds_{index % 3}" if index % 2 else None,
        "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    # A row of the type recorded in another project is not counted.
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": "stray", "project_id": "other", "object_type_id": "pump", "properties": {"rank": 10 ** 6},
        "source_asset_id": "ds_other", "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": 0, "updated_at": 0}])
    db.commit()


def bounded(label, call, expected):
    with SessionLocal() as db:
        with IdentityMapWatch() as watch:
            answer = call(db)
    check(answer == expected, f"{label} answers {expected!r}", answer)
    check(watch.peak <= CEILING, f"{label} held at most {CEILING} objects, not {CORPUS}", watch.peak)


def formula(text):
    return lambda db: analytics._eval_formula(text, db)


bounded("=COUNT", formula("=COUNT(pump)"), CORPUS)
bounded("=SUM", formula("=SUM(pump.rank)"), sum(range(CORPUS)))
bounded("=AVG", formula("=AVG(pump.rank)"), sum(range(CORPUS)) / CORPUS)
bounded("=MIN", formula("=MIN(pump.rank)"), 0)
bounded("=MAX", formula("=MAX(pump.rank)"), CORPUS - 1)
bounded("=SUM over text", formula("=SUM(pump.label)"), None)
bounded("=COUNT of a missing type", formula("=COUNT(nothing)"), 0)
bounded("a product's upstream datasets",
        lambda db: marketplace_ops._upstream_inputs(db, "object_type", "pump", project_id="default"),
        [{"kind": "dataset", "resource_id": "ds_0"}, {"kind": "dataset", "resource_id": "ds_1"},
         {"kind": "dataset", "resource_id": "ds_2"}])

print(f"analytics stream bounds: {passed} checks passed")
