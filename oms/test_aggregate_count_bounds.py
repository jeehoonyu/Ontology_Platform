"""A count aggregation asks the database for the count instead of loading the type.

Workshop's object-set aggregations and function variables, Slate's object aggregations, an
AIP agent's function tool, and an AIP Logic function's `object_count` condition and count
`object_aggregate` block each fetched every matching object and took the length of the
list, so a count over a large type held the whole table in memory. A count is now answered
by SQL; sum, avg, min and max read the values from a stream of batches, not one list. Measured as the high-water mark of the
session's identity map plus the rows the object-set query handed back, neither of which
varies with the host, and checked for the same answers.

Run from the repository root:  python oms/test_aggregate_count_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'aggregate_count_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import aip_agents, models, models_action, ontology_functions, production_auth, property_masking  # noqa: E402
from app import runtime, slate_runtime, workshop_runtime  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402,F401  (creates every table)

models.Base.metadata.create_all(bind=engine)
models_action.Base.metadata.create_all(bind=engine)

CORPUS = 3_000
CEILING = 100
NORTH = len([i for i in range(CORPUS) if i % 3 == 0])
passed = 0
ADMIN = production_auth.Principal("admin", "Admin", None, ["administrator"], ["view", "edit", "execute"],
                                  organization_id="org", project_ids=["*"])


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
        # The object-set query returns column tuples, which never enter the identity map.
        self._rows = runtime._logic_object_rows

        def counted(*args, **kwargs):
            rows, total = self._rows(*args, **kwargs)
            self.peak = max(self.peak, len(rows))
            return rows, total
        runtime._logic_object_rows = counted
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        runtime._logic_object_rows = self._rows
        return False


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}, "rank": {"type": "number"}},
                             created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump",
        "properties": {"site": "north" if index % 3 == 0 else "south", "rank": index},
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.add(ontology_functions.OntologyFunction(id="pump_count", display_name="count", kind="compute",
                                               object_type_id="pump", expression={"op": "count"},
                                               input_schema={}, created_at=1, updated_at=1))
    db.add(ontology_functions.OntologyFunction(id="rank_max", display_name="max", kind="compute",
                                               object_type_id="pump", expression={"op": "max", "field": "rank"},
                                               input_schema={}, created_at=1, updated_at=1))
    db.commit()


def bounded(label, call, expected):
    with SessionLocal() as db:
        with IdentityMapWatch() as watch:
            answer = call(db)
    check(answer == expected, f"{label} answers {expected}", answer)
    check(watch.peak <= CEILING, f"{label} held at most {CEILING} objects, not {CORPUS}", watch.peak)


def workshop(spec):
    return lambda db: workshop_runtime._resolve_one(db, spec, {}, {}, "default", mask=property_masking.CLEARED)


def slate(spec):
    return lambda db: slate_runtime._resolve_query(db, spec, {}, ADMIN)


def agent(function_id):
    return lambda db: aip_agents._run_tool(db, {"type": "function", "function_id": function_id}, "", {},
                                           project_id="default", mask=property_masking.CLEARED)["output"]


bounded("a Workshop count of the type",
        workshop({"definition_type": "object_set_aggregation", "object_type_id": "pump", "op": "count"}), CORPUS)
bounded("a Workshop count with a filter",
        workshop({"definition_type": "object_set_aggregation", "object_type_id": "pump", "op": "count",
                  "filters": {"site": "north"}}), NORTH)
bounded("a Workshop count function", workshop({"definition_type": "function", "function_id": "pump_count"}), CORPUS)
bounded("a Slate count of the type",
        slate({"type": "object_aggregation", "object_type_id": "pump", "op": "count"}), CORPUS)
bounded("a Slate count with a filter",
        slate({"type": "object_aggregation", "object_type_id": "pump", "op": "count", "filters": {"site": "north"}}),
        NORTH)
bounded("an agent's count function", agent("pump_count"), CORPUS)

# Value aggregations still read the values, now as a stream rather than one list.
bounded("a Workshop sum", workshop({"definition_type": "object_set_aggregation", "object_type_id": "pump", "op": "sum",
                                    "field": "rank", "filters": {"site": "north"}}), sum(range(0, CORPUS, 3)))
bounded("a Workshop max function", workshop({"definition_type": "function", "function_id": "rank_max"}), CORPUS - 1)
bounded("a Slate average", slate({"type": "object_aggregation", "object_type_id": "pump", "op": "avg", "field": "rank"}),
        sum(range(CORPUS)) / CORPUS)
bounded("an agent's max function", agent("rank_max"), CORPUS - 1)
bounded("a count that matches nothing", workshop({"definition_type": "object_set_aggregation", "object_type_id": "pump",
                                                  "op": "count", "filters": {"site": "east"}}), 0)
with SessionLocal() as db:
    check(workshop({"definition_type": "object_set_aggregation", "object_type_id": "pump", "op": "min",
                    "field": "rank", "filters": {"site": "east"}})(db) is None, "a min over nothing is None")
    check(slate({"type": "object_aggregation", "object_type_id": "pump", "op": "sum", "field": "site"})(db) == 0,
          "a sum over text is 0")

# AIP Logic: a condition on an object count, and a count block, read only the total.
from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(app)
LOGIC = {"id": "north_pumps", "display_name": "North pumps", "blocks": [
    {"type": "conditional",
     "condition": {"object_count": {"object_type_id": "pump", "filters": {"site": "north"}}, "op": "gte", "value": NORTH},
     "then": [{"type": "set_variable", "key": "branch", "value": "many"}],
     "else": [{"type": "set_variable", "key": "branch", "value": "few"}]},
    {"type": "object_aggregate", "object_type_id": "pump", "op": "count", "filters": {"site": "north"},
     "output": "north"},
]}
created = client.post("/logic-functions", json=LOGIC)
check(created.status_code in (200, 201), "the logic function is created", created.text[:300])
with IdentityMapWatch() as watch:
    ran = client.post("/logic-functions/north_pumps/run", json={"inputs": {}})
check(ran.status_code == 200, "the logic function runs", ran.text[:300])
outputs = ran.json()["outputs"]
check(outputs["branch"] == "many", "the condition compares the full count", outputs)
check(outputs["north"]["value"] == NORTH and outputs["north"]["count"] == NORTH, "the count block counts", outputs)
check(watch.peak <= CEILING, f"the run held at most {CEILING} objects, not {CORPUS}", watch.peak)
VALUE = {"id": "north_rank", "display_name": "North rank", "blocks": [
    {"type": "object_aggregate", "object_type_id": "pump", "op": "max", "field": "rank",
     "filters": {"site": "north"}, "output": "top"}]}
check(client.post("/logic-functions", json=VALUE).status_code in (200, 201), "the value function is created")
with IdentityMapWatch() as watch:
    top = client.post("/logic-functions/north_rank/run", json={"inputs": {}}).json()["outputs"]["top"]
check(top["value"] == max(range(0, CORPUS, 3)) and top["count"] == NORTH, "a max block still reads the values", top)
check(watch.peak <= CEILING, f"the max block held at most {CEILING} objects, not {NORTH}", watch.peak)

print(f"aggregate count bounds: {passed} checks passed")
