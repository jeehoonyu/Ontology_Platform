"""The Sentinel case list returns one page, not every case.

`GET /cases` read every case the caller could see in one query and masked each one,
so a deployment with a long case history returned all of it on every call. It now
takes `limit` (default 100, at most 1000) and `offset`, ordered by id.

Run from the repository root:  python oms/test_sentinel_case_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'sentinel_cases.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "cl-org", "display_name": "Org"}), "org", 201)
ok(client.post("/tenancy/projects", json={"id": "cl-beta", "organization_id": "cl-org", "display_name": "beta"}), "beta", 201)
ok(client.post("/domains/sentinel/bootstrap", json={"actor": "setup"}), "bootstrap sentinel")

CASES = 250
with SessionLocal() as db:
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"case-{i:04d}", "project_id": "default", "object_type_id": "sentinel_case",
         "properties": {"title": f"Case {i}"}, "lineage": {}, "created_at": 1, "updated_at": 1}
        for i in range(CASES)
    ])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"beta-case-{i}", "project_id": "cl-beta", "object_type_id": "sentinel_case",
         "properties": {"title": "hidden"}, "lineage": {}, "created_at": 1, "updated_at": 1}
        for i in range(5)
    ])
    db.commit()

analyst = production_auth.Principal("cl-analyst", "Analyst", None, ["viewer"], ["view"],
                                    organization_id="cl-org", project_ids=["default"])
app.dependency_overrides[production_auth.current_principal] = lambda: analyst

first = ok(client.get("/cases"), "default page")
check(len(first) == 100, f"default page holds 100 cases, got {len(first)}")
check([row["id"] for row in first] == [f"case-{i:04d}" for i in range(100)], "default page is ordered by id")

seen = []
offset = 0
while True:
    page = ok(client.get("/cases", params={"limit": 70, "offset": offset}), f"page at {offset}")
    check(len(page) <= 70, "a page holds at most its limit")
    if not page:
        break
    seen.extend(row["id"] for row in page)
    offset += 70
check(len(seen) == CASES, f"paging returns every visible case once, got {len(seen)}")
check(len(set(seen)) == CASES, "no case repeats across pages")
check(not any(case_id.startswith("beta-") for case_id in seen), "another project's cases stay hidden")

ok(client.get("/cases", params={"limit": 0}), "a zero limit is refused", 422)
ok(client.get("/cases", params={"limit": 1001}), "a limit above 1000 is refused", 422)
ok(client.get("/cases", params={"offset": -1}), "a negative offset is refused", 422)
check(len(ok(client.get("/cases", params={"limit": 1000}), "largest page")) == CASES, "a large page returns all 250")

app.dependency_overrides.clear()
print(f"Sentinel case list bounds verified: {passed} checks passed.")
