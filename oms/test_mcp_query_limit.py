"""`query_foundry_objects` returns a page of objects and the full count.

The MCP query tool sent every matching object of the type to the client, so a question
over a large type shipped the table. It now returns the first `limit` objects (100 unless
the call asks, at most 1000), with `count` still the number of matches and `truncated`
saying whether more exist. Measured as the rows the object-set query handed back, which
does not vary with the host.

Run from the repository root:  python oms/test_mcp_query_limit.py
"""
import os
import tempfile

_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_tmp.name, 'mcp_query_limit.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app import mcp_tools, models, runtime  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402

Base.metadata.create_all(bind=engine)
api = FastAPI()
api.include_router(mcp_tools.router)
client = TestClient(api)

CORPUS = 3_000
NORTH = len(range(0, CORPUS, 3))
passed = 0
fetched = []


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


original_rows = runtime._logic_object_rows


def counted(*args, **kwargs):
    rows, total = original_rows(*args, **kwargs)
    fetched.append(len(rows))
    return rows, total


runtime._logic_object_rows = counted

with SessionLocal() as db:
    db.add(models.ObjectType(id="pump", project_id="default", display_name="Pump", description="",
                             properties={"site": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [{
        "id": f"pump_{index:05d}", "project_id": "default", "object_type_id": "pump",
        "properties": {"site": "north" if index % 3 == 0 else "south"},
        "source_asset_id": None, "materialization_id": None, "is_active": True, "retired_at": None,
        "lineage": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()


def query(arguments):
    fetched.clear()
    response = client.post("/mcp/tools/query_foundry_objects/call", json={"arguments": arguments})
    check(response.status_code == 200, "the query answers", response.text[:300])
    return response.json()["result"]


catalog = client.get("/mcp/tools").json()
tool = next(t for t in (catalog.get("tools", catalog) if isinstance(catalog, dict) else catalog)
            if t["name"] == "query_foundry_objects")
check("limit" in tool["input_schema"], "the catalog lists the limit argument", tool)

result = query({"object_type_id": "pump"})
check(result["count"] == CORPUS, "count is every match", result["count"])
check(result["returned"] == 100 and len(result["objects"]) == 100, "100 objects by default", result["returned"])
check(result["truncated"] is True, "the result says more exist")
check(max(fetched) == 100, f"100 rows were read, not {CORPUS}", fetched)
check([o["id"] for o in result["objects"][:3]] == ["pump_00000", "pump_00001", "pump_00002"],
      "the first objects in order", result["objects"][:3])

result = query({"object_type_id": "pump", "filters": {"site": "north"}, "limit": 5})
check(result["count"] == NORTH and result["returned"] == 5, "a filter with a limit", result)
check([o["id"] for o in result["objects"]] == [f"pump_{i:05d}" for i in (0, 3, 6, 9, 12)],
      "the first five north pumps", result["objects"])

result = query({"object_type_id": "pump", "limit": 50_000})
check(result["returned"] == 1000 and max(fetched) == 1000, "a limit above 1000 is held to 1000", result["returned"])

result = query({"object_type_id": "pump", "limit": 0})
check(result["count"] == CORPUS and result["objects"] == [], "limit 0 returns only the count", result)

for bad in ("all", True, 2.5, None, -3):
    result = query({"object_type_id": "pump", "limit": bad})
    expected = 0 if bad == -3 else 100
    check(result["returned"] == expected, f"limit {bad!r} returns {expected}", result["returned"])

result = query({"object_type_id": "pump", "filters": {"site": "east"}})
check(result["count"] == 0 and result["truncated"] is False and result["objects"] == [],
      "no match is an empty, complete result", result)

print(f"mcp query limit: {passed} checks passed")
