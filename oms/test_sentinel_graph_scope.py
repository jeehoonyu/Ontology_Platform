"""Sentinel graph reads stay inside the caller's projects and mask sensitive values.

`GET /cases/{id}/graph`, `/timeline` and `/provenance`, `POST /graph/neighbors` and
`/graph/shortest-path`, the case agent routes and `GET /domains/sentinel/summary` walked every
link in the database and returned each object's raw properties. A caller who could view one case
saw objects of any project that a link reached, and every sensitive value on them. Reads now
follow only links whose two ends the caller may see, refuse an object of another project with a
404, and show `***` for each sensitive value. A hidden title never becomes a timeline label, a
summary line or a drafted report's title. Each case below failed before the change.

Run from the repository root:  python oms/test_sentinel_graph_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'sentinel_graph_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0
SECRET_TITLE = "Operation Nightjar"
SECRET_NAME = "Ana Secret"
BETA_CODE = "BETA-777-VAULT"


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "sg-org", "display_name": "Sentinel Org"}), "create organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "sg-org", "display_name": project}),
       f"create project {project}", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="sentinel_case", project_id="alpha", display_name="Case", description="",
                             properties={"title": {"type": "string", "sensitive": True}, "status": {"type": "string"},
                                         "event_time": {"type": "string"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="sentinel_entity", project_id="alpha", display_name="Entity", description="",
                             properties={"name": {"type": "string", "sensitive": True},
                                         "observed_at": {"type": "string"}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectType(id="vault", project_id="beta", display_name="Vault", description="",
                             properties={"code": {"type": "string"}}, created_at=1, updated_at=1))
    # What a drafted report needs, as the Sentinel bootstrap would leave it.
    db.add(models.ObjectType(id="sentinel_report", project_id="default", display_name="Report", description="",
                             properties={"title": {"type": "string"}}, created_at=1, updated_at=1))
    db.add(models.LinkType(id="case_has_report", project_id="default", display_name="has report", description="",
                           source_object_type_id="sentinel_case", target_object_type_id="sentinel_report",
                           cardinality="ONE_TO_MANY"))
    db.add(models.LinkType(id="case_mentions", project_id="alpha", display_name="mentions", description="",
                           source_object_type_id="sentinel_case", target_object_type_id="sentinel_entity",
                           cardinality="MANY_TO_MANY"))
    db.add(models.LinkType(id="entity_holds", project_id="alpha", display_name="holds", description="",
                           source_object_type_id="sentinel_entity", target_object_type_id="vault",
                           cardinality="MANY_TO_MANY"))
    db.add(models.ObjectInstance(id="case-a", project_id="alpha", object_type_id="sentinel_case",
                                 properties={"title": SECRET_TITLE, "status": "OPEN", "event_time": "2026-01-02"},
                                 lineage={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="sentinel_entity",
                                 properties={"name": SECRET_NAME, "observed_at": "2026-01-03"},
                                 lineage={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="v1", project_id="beta", object_type_id="vault",
                                 properties={"code": BETA_CODE}, lineage={}, created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="case-b", project_id="beta", object_type_id="sentinel_case",
                                 properties={"title": "Beta case", "status": "OPEN"},
                                 lineage={}, created_at=1, updated_at=1))
    db.add(models.LinkInstance(id="l-case-p1", project_id="alpha", link_type_id="case_mentions",
                               source_object_id="case-a", target_object_id="p1",
                               properties={"confidence": 0.9, "source_id": "case-a"}, created_at=1))
    # A link recorded in alpha whose far end is beta's, and one recorded in beta itself.
    db.add(models.LinkInstance(id="l-p1-v1", project_id="alpha", link_type_id="entity_holds",
                               source_object_id="p1", target_object_id="v1", properties={}, created_at=1))
    db.add(models.LinkInstance(id="l-p1-v1-beta", project_id="beta", link_type_id="entity_holds",
                               source_object_id="p1", target_object_id="v1", properties={}, created_at=1))
    db.commit()


def node_ids(graph):
    return {node["id"] for node in graph["nodes"]}


def edge_ends(graph):
    return {end for edge in graph["edges"] for end in (edge["source_object_id"], edge["target_object_id"])}


def props(graph, object_id):
    return next(node["properties"] for node in graph["nodes"] if node["id"] == object_id)


COPILOT = {"actor": "analyst"}

# The local administrator sees every project, so a walk from case-a reaches beta's vault.
admin = ok(client.get("/cases/case-a/graph"), "the administrator reads the case graph")
check({"case-a", "p1", "v1"} <= node_ids(admin), "the administrator's walk crosses projects", admin)
check(props(admin, "case-a")["title"] == SECRET_TITLE, "the administrator reads the title", admin)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="sg-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    graph = ok(client.get("/cases/case-a/graph"), "the analyst reads the case graph")
    check(node_ids(graph) == {"case-a", "p1"}, "the analyst's case graph stays in alpha", graph)
    check("v1" not in edge_ends(graph), "no edge reaches beta's vault", graph)
    check(BETA_CODE not in str(graph), "beta's values never appear", graph)
    check(props(graph, "case-a")["title"] == "***", "the case title is masked", graph)
    check(props(graph, "case-a")["status"] == "OPEN", "an ordinary value stays", graph)
    check(props(graph, "p1")["name"] == "***", "the entity name is masked", graph)

    neighbors = ok(client.post("/graph/neighbors", json={"object_id": "p1", "depth": 2}), "the analyst's neighbors")
    check(node_ids(neighbors) == {"case-a", "p1"}, "neighbors stay in alpha", neighbors)
    check(SECRET_NAME not in str(neighbors) and SECRET_TITLE not in str(neighbors), "neighbors are masked", neighbors)
    ok(client.post("/graph/neighbors", json={"object_id": "v1", "depth": 1}),
       "beta's vault is not found for the analyst", 404)

    ok(client.post("/graph/shortest-path", json={"source_id": "case-a", "target_id": "v1"}),
       "a path to beta's vault is not found", 404)
    path = ok(client.post("/graph/shortest-path", json={"source_id": "case-a", "target_id": "p1"}),
              "a path inside alpha")
    check(path["found"] and path["object_ids"] == ["case-a", "p1"], "the path inside alpha is found", path)
    check(SECRET_NAME not in str(path) and SECRET_TITLE not in str(path), "the path's nodes are masked", path)

    timeline = ok(client.get("/cases/case-a/timeline"), "the analyst's timeline")["timeline"]
    labels = {item["object_id"]: item["title"] for item in timeline}
    check(labels == {"case-a": "case-a", "p1": "p1"}, "a masked title or name falls back to the id", timeline)
    check(all(item["timestamp"] != "***" for item in timeline), "no masked timestamp", timeline)

    provenance = ok(client.get("/cases/case-a/provenance"), "the analyst's provenance")["provenance"]
    check({item["link_id"] for item in provenance} == {"l-case-p1"}, "provenance keeps alpha's own link", provenance)

    summary = ok(client.post("/cases/case-a/agent/summarize", json=COPILOT), "the analyst's case summary")
    check(SECRET_TITLE not in str(summary) and SECRET_NAME not in str(summary), "the summary hides both values", summary)
    check(summary["case"]["title"] == "***" and "case-a" in summary["summary"], "the summary names the case by id", summary)
    check(summary["entity_names"] == [] and "vault" not in summary["counts"], "no hidden name and no beta count", summary)

    ok(client.post("/cases/case-b/agent/missing-evidence", json=COPILOT), "beta's case has no gaps to list", 404)
    ok(client.post("/cases/case-b/agent/suggest-next-steps", json=COPILOT), "beta's case has no next steps", 404)
    ok(client.get("/cases/case-b/graph"), "beta's case graph is not found", 404)
    ok(client.get("/cases/case-b/timeline"), "beta's case timeline is not found", 404)
    ok(client.get("/cases/case-b/provenance"), "beta's case provenance is not found", 404)
    ok(client.get("/cases/case-b"), "beta's case is not found", 404)
    cases = ok(client.get("/cases"), "the analyst lists cases")
    check([case["id"] for case in cases] == ["case-a"], "the case list stays in alpha", cases)

    overview = ok(client.get("/domains/sentinel/summary"), "the analyst's Sentinel summary")
    check([case["id"] for case in overview["open_cases"]] == ["case-a"], "open cases stay in alpha", overview)
    check(overview["open_cases"][0]["title"] == "***", "an open case's title is masked", overview)
    check(overview["object_counts"]["sentinel_case"] == 1, "counts cover alpha only", overview)

    report = ok(client.post("/cases/case-a/agent/draft-report", json=COPILOT), "the analyst drafts a report")
    check(report["properties"]["title"] == "Report for case-a", "the drafted title uses the case id", report)
    check(SECRET_TITLE not in str(report), "the report carries no hidden value", report)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

with SessionLocal() as db:
    stored = db.query(models.ObjectInstance).filter(models.ObjectInstance.id == report["id"]).one()
    check(SECRET_TITLE not in str(stored.properties), "the stored report carries no hidden value", stored.properties)

CLEARED = production_auth.Principal("alpha-cleared", "Alpha cleared", None, ["operator"],
                                    ["view", "edit", "execute", "view_sensitive"],
                                    organization_id="sg-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: CLEARED
try:
    graph = ok(client.get("/cases/case-a/graph"), "a cleared alpha caller reads the case graph")
    check(props(graph, "case-a")["title"] == SECRET_TITLE, "a cleared caller reads the title", graph)
    check("v1" not in node_ids(graph), "clearance does not cross projects", graph)
    timeline = ok(client.get("/cases/case-a/timeline"), "a cleared caller's timeline")["timeline"]
    check(any(item["title"] == SECRET_TITLE for item in timeline), "a cleared caller's timeline uses the title", timeline)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"sentinel graph scope verified: {passed} checks passed")
