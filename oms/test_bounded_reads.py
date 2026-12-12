"""Read routes refuse limits outside their range, and an agent's context reads no more than it shows.

`GET /objects/{type}` passed any `limit` to SQL, so `limit=-1` (no limit in SQLite) or
`limit=100000000` read a whole type. `GET /objects/{type}/{id}/profile` did the same with
`linked_limit`, and `GET /agents/{id}/context` took any `limit`. Each now answers 422 outside its
range. `build_context_pack`, behind the agent context, AIP agents, notebooks and the
`object_count` automation, loaded every object of a type to keep its first few; it now stops at
the limit. Each case below failed before the change.

Run from the repository root:  python oms/test_bounded_reads.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'bounded_reads.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models, runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:400]}")
    return response.json() if response.content else {}


TOTAL = 3000
with SessionLocal() as db:
    db.add(models.ObjectType(id="br_item", project_id="default", display_name="Item", description="",
                             properties={"kind": {"type": "string"}}, created_at=1, updated_at=1))
    db.flush()
    db.bulk_save_objects([
        models.ObjectInstance(id=f"br-{index:05d}", project_id="default", object_type_id="br_item",
                              properties={"kind": "rare" if index % 100 == 0 else "common"},
                              lineage={}, created_at=1, updated_at=1)
        for index in range(TOTAL)
    ])
    db.commit()

# --- /objects/{type} ------------------------------------------------------------
for bad in (-1, 0, 10001, 100000000):
    ok(client.get(f"/objects/br_item?limit={bad}"), f"/objects refuses limit={bad}", 422)
    ok(client.get(f"/api/v1/objects/br_item?limit={bad}"), f"/api/v1/objects refuses limit={bad}", 422)
check(len(ok(client.get("/objects/br_item?limit=7"), "/objects limit=7")) == 7, "/objects returns seven")
check(len(ok(client.get("/objects/br_item"), "/objects default")) == 100, "/objects still defaults to 100")

# --- profile ----------------------------------------------------------------------
for bad in (-1, 1001):
    ok(client.get(f"/objects/br_item/br-00000/profile?linked_limit={bad}"), f"profile refuses linked_limit={bad}", 422)
ok(client.get("/objects/br_item/br-00000/profile?linked_limit=10"), "profile linked_limit=10")

# --- agent context ------------------------------------------------------------------
ok(client.post("/agents", json={"id": "br_agent", "display_name": "Bounded agent",
                                "allowed_object_types": ["br_item"], "allowed_actions": []}), "create agent")
for bad in (0, 101, 100000):
    ok(client.get(f"/agents/br_agent/context?limit={bad}"), f"agent context refuses limit={bad}", 422)
pack = ok(client.get("/agents/br_agent/context?limit=3"), "agent context limit=3")
check([len(p["objects"]) for p in pack["packs"]] == [3], "the pack holds three objects", pack)

# --- build_context_pack reads no more than it shows --------------------------------
loaded = {"count": 0}


@event.listens_for(models.ObjectInstance, "load")
def _count_load(target, context):
    loaded["count"] += 1


with SessionLocal() as db:
    loaded["count"] = 0
    pack = runtime.build_context_pack(db, allowed_object_types=["br_item"], limit=5, project_id="default")
    check(len(pack["packs"][0]["objects"]) == 5, "an unfiltered pack shows five", pack)
    check(loaded["count"] == 5, f"an unfiltered pack loads five objects, not {loaded['count']}")

with SessionLocal() as db:
    loaded["count"] = 0
    pack = runtime.build_context_pack(db, allowed_object_types=["br_item"], filters={"br_item": {"kind": "rare"}},
                                      limit=3, project_id="default")
    ids = [obj["id"] for obj in pack["packs"][0]["objects"]]
    check(ids == ["br-00000", "br-00100", "br-00200"], "a filtered pack keeps the first matches", ids)
    check(loaded["count"] <= 1000, f"a filtered pack stops early, loaded {loaded['count']} of {TOTAL}")

with SessionLocal() as db:
    pack = runtime.build_context_pack(db, allowed_object_types=["br_item"], filters={"br_item": {"kind": "rare"}},
                                      limit=100000, project_id="default")
    check(len(pack["packs"][0]["objects"]) == TOTAL // 100, "a large limit still finds every match")
    pack = runtime.build_context_pack(db, allowed_object_types=["br_item"], limit=0, project_id="default")
    check(pack["packs"][0]["objects"] == [], "a limit of 0 shows none")

event.remove(models.ObjectInstance, "load", _count_load)
print(f"bounded reads verified: {passed} checks passed")
