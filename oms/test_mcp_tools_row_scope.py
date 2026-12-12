"""The MCP object tools read a type's rows only from the type's own project.

`query_foundry_objects` and `aggregate_foundry_objects` checked that the caller may see the
object type, then read every row of that type in every project, so a row of the type
recorded in another project (one the caller may not see) came back in the result and in
the totals. Each case below failed before the change.

Run from the repository root:  python oms/test_mcp_tools_row_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'mcp_rows.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "mr-org", "display_name": "MCP Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "mr-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="customer", project_id="alpha", display_name="Customer", description="",
                             properties={"tier": {"type": "string"}, "spend": {"type": "number"}},
                             created_at=1, updated_at=1))
    for i, (tier, spend) in enumerate([("gold", 100), ("gold", 300), ("silver", 50)], start=1):
        db.add(models.ObjectInstance(id=f"c{i}", project_id="alpha", object_type_id="customer",
                                     properties={"tier": tier, "spend": spend}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="beta-row", project_id="beta", object_type_id="customer",
                                 properties={"tier": "gold", "spend": 999999, "note": "beta only"}, created_at=1, updated_at=1))
    db.commit()

QUERY = {"arguments": {"object_type_id": "customer", "filters": {"tier": "gold"}}}
AGGREGATE = {"arguments": {"object_type_id": "customer", "group_by": "tier", "metric": "spend", "agg": "sum"}}

for who, principal in (
    ("the administrator", None),
    ("an administrator limited to alpha", production_auth.Principal("alpha-admin", "Alpha admin", None, ["administrator"], ["view", "execute", "administer"],
                                                  organization_id="mr-org", project_ids=["alpha"])),
):
    if principal is not None:
        app.dependency_overrides[production_auth.current_principal] = lambda p=principal: p
    try:
        q = ok(client.post("/mcp/tools/query_foundry_objects/call", json=QUERY), f"{who} queries customers")["result"]
        check(q["count"] == 2 and sorted(o["id"] for o in q["objects"]) == ["c1", "c2"],
              f"{who} reads only alpha's rows", q)
        check("beta only" not in str(q), f"{who} sees nothing of beta's row", q)
        a = ok(client.post("/mcp/tools/aggregate_foundry_objects/call", json=AGGREGATE), f"{who} aggregates")["result"]
        gold = {g["group"]: g for g in a["groups"]}["gold"]
        check(gold["count"] == 2 and gold["value"] == 400, f"{who}'s gold total counts only alpha's rows", a)
    finally:
        app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"mcp tools row scope: {passed} checks passed")
