"""Object Explorer charts stream the object set instead of holding it as one list.

The histogram, property stats, listogram, statistics table, single statistic and grid plot,
the MCP `aggregate_foundry_objects` tool and Quiver's charts over objects, each asked `_logic_object_rows` for a billion rows and kept every row, with its whole
property map, until the chart was drawn. They now fold `_logic_object_stream`, which reads
the same rows in batches. Checked as: no chart reads the object set as a list, each chart
gives the answer worked out here from the corpus, and the stream matches the list for
filters SQL can and cannot express.

Run from the repository root:  python oms/test_explorer_stream_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'explorer_stream_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from collections import Counter  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import models, runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
SITES = ("north", "south", "east")
passed = 0
listed = []


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def props(index):
    return {"site": SITES[index % 3], "rank": index, "tier": "gold" if index % 5 == 0 else "basic",
            "note": None if index % 7 == 0 else f"n{index % 4}"}


with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}, "rank": {"type": "number"}},
                             created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump", "properties": props(index),
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()

# The stream keeps the list's matching for a filter SQL expresses and for one it cannot.
with SessionLocal() as db:
    for filters in ({}, {"site": "north"}, {"note": None}, {"site": "north", "note": None}, {"site": "west"}):
        rows, total = runtime._logic_object_rows(db, "pump", filters, limit=10 ** 9, project_id="default")
        streamed = list(runtime._logic_object_stream(db, "pump", filters, project_id="default"))
        check(sorted(r.id for r in streamed) == sorted(r.id for r in rows) and len(streamed) == total,
              f"the stream matches the list for {filters}", (len(streamed), total))

original_rows = runtime._logic_object_rows


def spy(*args, **kwargs):
    rows, total = original_rows(*args, **kwargs)
    listed.append(len(rows))
    return rows, total


runtime._logic_object_rows = spy


def chart(path, body):
    listed.clear()
    response = client.post(f"/object-explorer/{path}", json={"object_type_id": "pump", **body})
    check(response.status_code == 200, f"{path} answers", response.text[:300])
    check(max(listed, default=0) < 1_000, f"{path} read no list of {CORPUS} rows", listed)
    return response.json()


ranks = list(range(CORPUS))
north = [i for i in ranks if i % 3 == 0]

result = chart("histogram", {"field": "rank", "bins": 3})
check([b["count"] for b in result["buckets"]] == [1000, 1000, 1000], "the numeric histogram", result["buckets"])
result = chart("histogram", {"field": "tier", "filters": {"site": "north"}})
expected = Counter("gold" if i % 5 == 0 else "basic" for i in north)
check({b["value"]: b["count"] for b in result["buckets"]} == dict(expected), "the categorical histogram", result)

result = chart("property-stats", {"field": "note"})
notes = [props(i)["note"] for i in ranks]
check(result["count"] == CORPUS and result["null"] == notes.count(None)
      and result["distinct"] == len({n for n in notes if n is not None}), "property stats", result)

result = chart("listogram", {"field": "site", "exclude": ["east"]})
check(result["categories"] == [{"value": "north", "count": 1000}, {"value": "south", "count": 1000}]
      and result["total"] == 2000, "the listogram", result)

result = chart("statistics-table", {"fields": ["rank", "note", "rank"], "filters": {"site": "north"}})
rank_row = result["rows"][0]
check(rank_row == {"field": "rank", "count": len(north), "distinct": len(north), "min": 0, "max": max(north),
                   "avg": round(sum(north) / len(north), 6), "sum": round(sum(north), 6)}, "the rank row", rank_row)
check(result["rows"][2] == rank_row and result["rows"][1]["field"] == "note"
      and result["rows"][1]["count"] == len([i for i in north if i % 7]), "every requested row, in order", result)

result = chart("single-statistic", {"field": "rank", "statistic": "sum", "filters": {"note": None}})
check(result["value"] == sum(i for i in ranks if i % 7 == 0), "a statistic under a filter SQL cannot express", result)

result = chart("grid-plot", {"row_field": "site", "col_field": "tier"})
cells = {(c["row"], c["col"]): c["count"] for c in result["cells"]}
expected = Counter((props(i)["site"], props(i)["tier"]) for i in ranks)
check(cells == dict(expected) and result["row_values"] == sorted(SITES), "the grid plot", result)

# The MCP aggregate tool folds the same stream into its groups.
listed.clear()
response = client.post("/mcp/tools/aggregate_foundry_objects/call", json={"arguments": {
    "object_type_id": "pump", "group_by": "site", "metric": "rank", "agg": "max"}})
check(response.status_code == 200, "the MCP aggregate answers", response.text[:300])
check(max(listed, default=0) < 1_000, f"the MCP aggregate read no list of {CORPUS} rows", listed)
groups = {g["group"]: g for g in response.json()["result"]["groups"]}
check(groups["north"] == {"group": "north", "count": 1000, "value": max(north)}, "the MCP groups", groups)

# Quiver's series and group charts fold the same stream.
listed.clear()
response = client.post("/quiver/timeseries/from-objects", json={
    "object_type_id": "pump", "time_field": "rank", "value_field": "rank"})
check(response.status_code == 200, "the Quiver series answers", response.text[:300])
check(max(listed, default=0) < 1_000, f"the Quiver series read no list of {CORPUS} rows", listed)
series = response.json()
check(series["count"] == CORPUS and series["series"][0] == {"t": 0, "v": 0}
      and series["series"][-1] == {"t": CORPUS - 1, "v": CORPUS - 1}, "the Quiver series", series["count"])

print(f"explorer stream bounds: {passed} checks passed")
