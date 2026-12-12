"""Vertex graphs, explorations and templates keep to the caller's projects.

audit_tenancy_scope lists vertex_ops among reads that never consulted
semantic_scope. A caller scoped to one project could seed a graph with another
project's object, walk links into another project's objects, and read, list or
change any graph or template anyone had made. Graphs have no project column:
a graph is made of objects and links, so it is visible only when every object
and link it holds is in the caller's projects. Each case below failed before
the change.

Run from the repository root:  python oms/test_vertex_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, models_action, production_auth  # noqa: E402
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


def missing(response, detail, label):
    check(response.status_code == 404 and response.json().get("detail") == detail, label,
          f"{response.status_code} {response.text[:400]}")


ok(client.post("/tenancy/organizations", json={"id": "vtx-org", "display_name": "Vertex Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "vtx-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p in ("alpha", "beta"):
        db.add(models.ObjectType(id=f"{p}_person", project_id=p, display_name=f"{p} person", description="",
                                 properties={"name": {"type": "string"}, "start_ms": {"type": "integer"}},
                                 created_at=1, updated_at=1))
        db.add(models.LinkType(id=f"{p}_knows", project_id=p, display_name="knows", description=None,
                               source_object_type_id=f"{p}_person", target_object_type_id=f"{p}_person",
                               cardinality="MANY_TO_MANY"))
    for oid, p, name in (("a1", "alpha", "Ann"), ("a2", "alpha", "Abe"), ("b1", "beta", "Bea")):
        db.add(models.ObjectInstance(id=oid, project_id=p, object_type_id=f"{p}_person",
                                     properties={"name": name, "start_ms": 1000}, created_at=1, updated_at=1))
    db.add(models.LinkInstance(id="la", project_id="alpha", link_type_id="alpha_knows",
                               source_object_id="a1", target_object_id="a2", properties={"weight": 1}, created_at=1))
    # Beta's own link out of an alpha object, and an alpha-stored link pointing into beta.
    db.add(models.LinkInstance(id="lx", project_id="beta", link_type_id="beta_knows",
                               source_object_id="a2", target_object_id="b1", properties={"weight": 5}, created_at=1))
    db.add(models.LinkInstance(id="ly", project_id="alpha", link_type_id="alpha_knows",
                               source_object_id="a2", target_object_id="b1", properties={"weight": 7}, created_at=1))
    db.commit()

# The local administrator (every project) builds a graph that reaches into beta,
# a graph inside alpha only, and a template over beta's type.
mixed = ok(client.post("/vertex/graphs", json={"id": "mixed", "display_name": "Mixed", "seed_object_ids": ["a1"]}),
           "admin builds a graph")
explored = ok(client.post("/vertex/graphs/mixed/explore", json={"direction": "both", "depth": 3}), "admin explores it")
check(sorted(n["id"] for n in explored["graph"]["nodes"]) == ["a1", "a2", "b1"], "an unscoped caller still walks into beta",
      explored["graph"]["nodes"])
ok(client.post("/vertex/graphs", json={"id": "alpha_only", "display_name": "Alpha only", "seed_object_ids": ["a1", "a2"]}),
   "admin builds an alpha-only graph")
scenario = ok(client.post("/vertex/graphs/mixed/scenarios", json={"parameter_overrides": {"b1": {"name": "x"}}}),
              "admin runs a scenario on the mixed graph")
ok(client.post("/vertex/templates", json={"id": "beta_tpl", "display_name": "Beta",
                                         "object_params": [{"name": "root", "object_type_id": "beta_person"}]}),
   "admin makes a template over beta's type")

ALPHA = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit"],
                                  organization_id="vtx-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    # Seeding.
    missing(client.post("/vertex/graphs", json={"display_name": "Spy", "seed_object_ids": ["b1"]}),
            "Seed object 'b1' not found", "another project's seed answers like a missing one")
    missing(client.post("/vertex/graphs", json={"display_name": "Spy", "seed_object_ids": ["nope"]}),
            "Seed object 'nope' not found", "a missing seed still answers 404")
    ok(client.post("/vertex/graphs", json={"id": "mine", "display_name": "Mine", "seed_object_ids": ["a1"]}),
       "alpha builds a graph from its own object")

    # Exploring walks only alpha's links into alpha's objects.
    walk = ok(client.post("/vertex/graphs/mine/explore", json={"direction": "both", "depth": 3}), "alpha explores")
    check(sorted(n["id"] for n in walk["graph"]["nodes"]) == ["a1", "a2"], "beta's object is never reached",
          walk["graph"]["nodes"])
    check([e["id"] for e in walk["graph"]["edges"]] == ["la"], "neither beta's link nor a link into beta is added",
          walk["graph"]["edges"])
    missing(client.post("/vertex/graphs/mine/explore", json={"link_type_id": "beta_knows", "direction": "both"}),
            "LinkType 'beta_knows' not found", "another project's link type answers like a missing one")
    missing(client.post("/vertex/graphs/mine/links/merge", json={"link_type_id": "beta_knows"}),
            "LinkType 'beta_knows' not found", "merging by another project's link type answers like a missing one")

    # Graphs holding anything of beta's are hidden.
    listed = sorted(g["id"] for g in ok(client.get("/vertex/graphs"), "list graphs"))
    check(listed == ["alpha_only", "mine"], "the list leaves out the graph that reaches beta", listed)
    ok(client.get("/vertex/graphs/alpha_only"), "a graph of alpha's objects made by someone else is visible")
    detail = "VtxGraph 'mixed' not found"
    for method, path, body in (
        ("get", "/vertex/graphs/mixed", None),
        ("post", "/vertex/graphs/mixed/explore", {"direction": "both"}),
        ("post", "/vertex/graphs/mixed/links/merge", {}),
        ("post", "/vertex/graphs/mixed/layout", {"layout_type": "grid"}),
        ("post", "/vertex/graphs/mixed/filter", {"property": "name", "op": "exists"}),
        ("post", "/vertex/graphs/mixed/style", {"node_styling": {"color": "red"}}),
        ("post", "/vertex/graphs/mixed/events", {"event_object_type_id": "alpha_person", "start_time_field": "start_ms"}),
        ("get", "/vertex/graphs/mixed/timeline", None),
        ("post", "/vertex/graphs/mixed/timeline/filter", {"start_ms": 0, "end_ms": 5000}),
        ("post", "/vertex/graphs/mixed/scenarios", {"parameter_overrides": {}}),
        ("get", f"/vertex/graphs/mixed/scenarios/{scenario['id']}", None),
    ):
        response = getattr(client, method)(path, **({"json": body} if body is not None else {}))
        missing(response, detail, f"{method} {path} answers the mixed graph like a missing one")

    # Templates.
    missing(client.post("/vertex/templates", json={"display_name": "Spy",
                                                   "object_params": [{"name": "r", "object_type_id": "beta_person"}]}),
            "ObjectType 'beta_person' not found", "a template over another project's type")
    missing(client.post("/vertex/templates", json={"display_name": "Spy",
                                                   "search_arounds": [{"link_type_id": "beta_knows"}]}),
            "LinkType 'beta_knows' not found", "a template walking another project's link type")
    ok(client.post("/vertex/templates", json={"id": "alpha_tpl", "display_name": "Alpha",
                                             "object_params": [{"name": "root", "object_type_id": "alpha_person"}],
                                             "search_arounds": [{"direction": "both", "depth": 3}]}),
       "alpha makes a template over its own type")
    check([t["id"] for t in ok(client.get("/vertex/templates"), "list templates")] == ["alpha_tpl"],
          "the template list leaves out beta's template")
    missing(client.post("/vertex/templates/beta_tpl/execute", json={"object_param_values": {"root": "b1"}}),
            "VtxTemplate 'beta_tpl' not found", "beta's template answers like a missing one")
    missing(client.post("/vertex/templates/alpha_tpl/execute", json={"object_param_values": {"root": "b1"}}),
            "Object 'b1' for param 'root' not found", "beta's object as a parameter answers like a missing one")
    run = ok(client.post("/vertex/templates/alpha_tpl/execute", json={"object_param_values": {"root": "a1"}}),
             "alpha runs its template")
    check(sorted(n["id"] for n in run["nodes"]) == ["a1", "a2"] and [e["id"] for e in run["edges"]] == ["la"],
          "the template run stays inside alpha", run)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    actors = {row.actor for row in db.query(models_action.AuditLog).filter(
        models_action.AuditLog.subject_id.in_(["mine", "alpha_tpl"])).all()}
check(actors == {"alpha-analyst"}, "the audit log names the caller, not 'system'", actors)

print(f"VERTEX PROJECT SCOPE verified: {passed} assertions passed.")
