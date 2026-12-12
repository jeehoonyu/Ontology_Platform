"""Investigations respect sensitive-property masking.

`GET /investigations/{id}` returned every referenced object's properties and merge lineage,
and `GET /investigations/{id}/graph` put the properties on each object node and used a
sensitive `name` as the node label, for any caller who could view the investigation. A
caller without `view_sensitive` now sees `***` for each sensitive value, and a node falls
back to `title` or its id when `name` is masked. Each case below failed before the change.

Run from the repository root:  python oms/test_investigation_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'investigation_masking.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "inv-org", "display_name": "Cases Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "inv-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string", "sensitive": True}, "title": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"name": "Ana Secret", "title": "Analyst", "salary": 123456},
                                 lineage={"merge_conflicts": {"p9": {"salary": 999999, "title": "Lead"}}},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p2", project_id="alpha", object_type_id="person",
                                 properties={"name": "Bo Hidden", "salary": 98765}, created_at=1, updated_at=1))
    db.commit()

REFS = [{"object_type_id": "person", "object_id": "p1"}, {"object_type_id": "person", "object_id": "p2"}]
case = ok(client.post("/investigations", json={"id": "case1", "project_id": "alpha", "display_name": "Case",
                                               "object_refs": REFS}), "create an investigation")["id"]


def objects_by_id(detail):
    return {obj["id"]: obj for obj in detail["objects"]}


def object_nodes(graph):
    return {node["id"]: node for node in graph["nodes"] if node["kind"] == "object"}


admin = objects_by_id(ok(client.get(f"/investigations/{case}"), "the administrator reads the investigation"))
check(admin["p1"]["properties"]["salary"] == 123456 and admin["p1"]["properties"]["name"] == "Ana Secret",
      "the administrator reads every value", admin)
admin_graph = object_nodes(ok(client.get(f"/investigations/{case}/graph"), "the administrator reads the graph"))
check(admin_graph["object:p1"]["label"] == "Ana Secret" and admin_graph["object:p2"]["label"] == "Bo Hidden",
      "the administrator's labels use name", admin_graph)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="inv-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    detail = ok(client.get(f"/investigations/{case}"), "the analyst reads the investigation")
    seen = objects_by_id(detail)
    check(seen["p1"]["properties"] == {"name": "***", "title": "Analyst", "salary": "***"},
          "sensitive values are masked in the detail", seen)
    check(seen["p1"]["lineage"]["merge_conflicts"]["p9"] == {"salary": "***", "title": "Lead"},
          "merge lineage is masked in the detail", seen)
    graph = ok(client.get(f"/investigations/{case}/graph"), "the analyst reads the graph")
    nodes = object_nodes(graph)
    check(nodes["object:p1"]["properties"]["salary"] == "***", "sensitive values are masked on graph nodes", nodes)
    check(nodes["object:p1"]["label"] == "Analyst", "a masked name falls back to title", nodes)
    check(nodes["object:p2"]["label"] == "p2", "with no title the label falls back to the id", nodes)
    for secret in ("Ana Secret", "Bo Hidden", "123456", "98765", "999999"):
        check(secret not in str(detail) and secret not in str(graph), f"{secret!r} appears nowhere the analyst reads")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    check(db.get(models.ObjectInstance, "p1").properties["salary"] == 123456, "reading changed nothing")

print(f"investigation masking: {passed} checks passed")
