"""A pipeline's link step reads its objects and links in batches.

A legacy pipeline's `link_objects` step read, for each record, its source object, its target
object, whether its link already existed and, for a restricted cardinality, whether a link of
the type already held each end: up to five queries a record. Those are now read for the batch,
500 ids a query. Measured as the number of statements, and checked against the links, skips
and refusals worked out here.

Run from the repository root:  python oms/test_link_hydration_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'link_hydration_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402,F401
from app.runtime import hydrate_links  # noqa: E402

CORPUS = 1_000
STATEMENT_CEILING = 15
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


def object_row(object_id, type_id, project="default"):
    return {"id": object_id, "project_id": project, "object_type_id": type_id, "properties": {}, "created_at": 1, "updated_at": 1}


with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": "default", "display_name": type_id, "description": None, "properties": {}, "created_at": 1, "updated_at": 1}
        for type_id in ("pump", "site", "valve")])
    db.execute(models.LinkType.__table__.insert(), [
        {"id": link_id, "project_id": "default", "display_name": link_id, "source_object_type_id": "pump",
         "target_object_type_id": "site", "cardinality": cardinality, "created_at": 1, "updated_at": 1}
        for link_id, cardinality in (("pump_site", "MANY_TO_MANY"), ("pump_home", "MANY_TO_ONE"), ("pump_pair", "ONE_TO_ONE"))])
    db.execute(models.ObjectInstance.__table__.insert(),
               [object_row(f"pump_{i:05d}", "pump") for i in range(CORPUS)]
               + [object_row(f"site_{i:05d}", "site") for i in range(CORPUS)]
               + [object_row("valve_1", "valve"), object_row("foreign_site", "site", "elsewhere")])
    # Already present: the link of record 0, and a home for pump 1 under another id.
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": "pump_site:pump_00000:site_00000", "project_id": "default", "link_type_id": "pump_site",
         "source_object_id": "pump_00000", "target_object_id": "site_00000", "properties": {"note": "old"}, "created_at": 1},
        {"id": "home_of_pump_1", "project_id": "default", "link_type_id": "pump_home",
         "source_object_id": "pump_00001", "target_object_id": "site_00009", "properties": {}, "created_at": 1},
        {"id": "pair_of_site_2", "project_id": "default", "link_type_id": "pump_pair",
         "source_object_id": "pump_00099", "target_object_id": "site_00002", "properties": {}, "created_at": 1}])
    db.commit()


def links(link_type_id):
    with SessionLocal() as db:
        return {row.id: (row.source_object_id, row.target_object_id, row.properties)
                for row in db.query(models.LinkInstance).filter(models.LinkInstance.link_type_id == link_type_id)}


def run(records, step):
    with SessionLocal() as db, StatementCount() as counted:
        _, metrics = hydrate_links(db, records, step)
        db.commit()
    return metrics, counted.count


records = [{"src": f"pump_{i:05d}", "dst": f"site_{i:05d}", "weight": i} for i in range(CORPUS)]
records += [
    {"src": "pump_00005", "dst": None},          # missing end: skipped
    {"src": "no_such_pump", "dst": "site_00005"},  # unknown object: skipped
    {"src": "valve_1", "dst": "site_00005"},     # wrong source type: skipped
]
step = {"link_type_id": "pump_site", "source_object_id_field": "src", "target_object_id_field": "dst", "property_map": {"weight": "$weight"}}
metrics, many_count = run(records, step)
check(metrics == {"materialized_links": CORPUS - 1, "skipped_links": 3}, "every new link is made and the bad rows skipped", metrics)
check(many_count <= STATEMENT_CEILING, "a many-to-many link step stays bounded", many_count)
rows = links("pump_site")
check(rows["pump_site:pump_00000:site_00000"] == ("pump_00000", "site_00000", {"note": "old"}), "an existing link is left as it was")
check(all(rows[f"pump_site:pump_{i:05d}:site_{i:05d}"] == (f"pump_{i:05d}", f"site_{i:05d}", {"weight": i}) for i in range(1, CORPUS)),
      "each new link carries its ends and properties")
check(len(rows) == CORPUS, "no other link is made", len(rows))

# Running the same records again makes nothing new.
metrics, repeat_count = run(records, step)
check(metrics == {"materialized_links": 0, "skipped_links": 3}, "a repeat run makes no link", metrics)

# Many-to-one: a pump that already has a home is refused another; the rest get one.
home = {**step, "link_type_id": "pump_home"}
metrics, home_count = run(records[:CORPUS], home)
check(metrics == {"materialized_links": CORPUS - 1, "skipped_links": 1}, "only the pump that already has a home is skipped", metrics)
check(home_count <= STATEMENT_CEILING, "a many-to-one link step stays bounded", home_count)
rows = links("pump_home")
check("pump_home:pump_00001:site_00001" not in rows and rows["home_of_pump_1"][1] == "site_00009", "pump 1 keeps its home")

# One-to-one: a pump or site already paired refuses another; the step's own existing link is not
# counted against itself.
pair = {**step, "link_type_id": "pump_pair"}
metrics, pair_count = run(records[:CORPUS], pair)
check(metrics == {"materialized_links": CORPUS - 2, "skipped_links": 2}, "only the already paired pump and site are skipped", metrics)
check(pair_count <= STATEMENT_CEILING, "a one-to-one link step stays bounded", pair_count)
metrics, _ = run(records[:CORPUS], pair)
check(metrics == {"materialized_links": 0, "skipped_links": 2}, "a repeat one-to-one run does not count a link against itself", metrics)

# A record whose target is in another project stops the step, as before.
try:
    run([{"src": "pump_00003", "dst": "foreign_site"}], step)
    raised = None
except ValueError as error:
    raised = str(error)
check(raised == "Link hydration crosses a project boundary", "a cross-project link is refused", raised)

print(f"link hydration bounds: {passed} checks passed; {CORPUS} records took {many_count} statements "
      f"(many-to-one {home_count}, one-to-one {pair_count}; ceiling {STATEMENT_CEILING}).")
tmpdir.cleanup()
