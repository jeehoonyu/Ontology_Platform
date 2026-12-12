"""Vertex graphs respect sensitive-property masking.

A Vertex graph copies each object's properties onto its nodes and has no project of its
own, so every route that returned the graph showed sensitive values to any caller who
could see it. The filter compared against a sensitive value, the timeline read a sensitive
time field, and a scenario's baseline and diff repeated sensitive values. A caller without
`view_sensitive` now reads `***`, a filter on a masked property is refused, and a masked
time field gives the node no time. Each case below failed before the change.

Run from the repository root:  python oms/test_vertex_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_masking.db')}"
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


ok(client.post("/tenancy/organizations", json={"id": "vx-org", "display_name": "Graph Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "vx-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string"}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True},
                                         "hired_ms": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for i, (name, team, salary, hired) in enumerate([("Ana", "red", 123456, 7770001), ("Bo", "blue", 98765, 7770002)], start=1):
        db.add(models.ObjectInstance(id=f"p{i}", project_id="alpha", object_type_id="person",
                                     properties={"name": name, "team": team, "salary": salary, "hired_ms": hired},
                                     created_at=1, updated_at=1))
    db.commit()

graph = ok(client.post("/vertex/graphs", json={"id": "g1", "display_name": "People", "seed_object_ids": ["p1", "p2"]}),
           "the administrator builds a graph")
check({n["id"]: n["properties"]["salary"] for n in graph["nodes"]} == {"p1": 123456, "p2": 98765},
      "the administrator reads salary on the nodes", graph)
ok(client.post("/vertex/graphs/g1/events", json={"event_object_type_id": "person", "start_time_field": "hired_ms"}),
   "configure the timeline on a sensitive time field")
check(ok(client.get("/vertex/graphs/g1/timeline"), "admin timeline")["count"] == 2, "the administrator sees two events")
admin_scenario = ok(client.post("/vertex/graphs/g1/scenarios", json={
    "display_name": "Raise", "parameter_overrides": {"p1": {"salary": 150000}}}), "the administrator runs a scenario")
check(admin_scenario["diff"]["p1"]["salary"] == {"baseline": 123456, "scenario": 150000},
      "the administrator's diff shows the baseline salary", admin_scenario)

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="vx-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
read = []
try:
    def nodes_of(payload):
        return {n["id"]: n["properties"] for n in payload["nodes"]}

    seen = ok(client.get("/vertex/graphs/g1"), "the analyst reads the graph")
    read.append(seen)
    check(nodes_of(seen)["p1"] == {"name": "Ana", "team": "red", "salary": "***", "hired_ms": "***"},
          "sensitive values are masked on the nodes", seen)
    listed = ok(client.get("/vertex/graphs"), "the analyst lists graphs")
    read.append(listed)
    check(nodes_of(listed[0])["p2"]["salary"] == "***", "the list masks the nodes too", listed)
    laid_out = ok(client.post("/vertex/graphs/g1/layout", json={"layout_type": "circular"}), "the analyst lays out the graph")
    read.append(laid_out)
    check(nodes_of(laid_out)["p1"]["salary"] == "***", "the layout response masks the nodes", laid_out)

    refused = client.post("/vertex/graphs/g1/filter", json={"property": "salary", "op": "gt", "value": 100000})
    check(refused.status_code == 403 and refused.json()["detail"]["fields"] == ["salary"],
          "a filter on a masked property is refused", refused.text)
    filtered = ok(client.post("/vertex/graphs/g1/filter", json={"property": "team", "op": "eq", "value": "red"}),
                  "a filter on an unmasked property")
    read.append(filtered)
    check(filtered["matched"] == 1 and nodes_of(filtered["graph"])["p1"]["salary"] == "***",
          "an unmasked filter still works and its graph is masked", filtered)

    timeline = ok(client.get("/vertex/graphs/g1/timeline"), "the analyst reads the timeline")
    read.append(timeline)
    check(timeline["count"] == 0, "a masked time field gives no events", timeline)
    window = ok(client.post("/vertex/graphs/g1/timeline/filter", json={"start_ms": 0, "end_ms": 7770001}),
                "the analyst filters the timeline")
    read.append(window)
    check(window["matched"] == 2 and window["faded"] == 0, "a masked time field never fades a node", window)

    scenario = ok(client.post("/vertex/graphs/g1/scenarios", json={
        "display_name": "Guess", "parameter_overrides": {"p1": {"salary": 1}}}), "the analyst runs a scenario")
    read.append(scenario)
    check(scenario["diff"]["p1"]["salary"] == {"baseline": "***", "scenario": 1}, "the diff masks the baseline", scenario)
    check(scenario["scenario_output"]["p1"]["salary"] == 1 and scenario["baseline"]["p1"]["salary"] == "***",
          "the scenario keeps its own value and masks the baseline", scenario)
    stored = ok(client.get(f"/vertex/graphs/g1/scenarios/{admin_scenario['id']}"),
                "the analyst reads the administrator's scenario")
    read.append(stored)
    check(stored["baseline"]["p1"]["salary"] == "***" and stored["baseline"]["p2"]["salary"] == "***",
          "a stored baseline is masked on read", stored)
    check(stored["scenario_output"]["p1"]["salary"] == 150000 and stored["scenario_output"]["p2"]["salary"] == "***",
          "a stored output keeps the scenario's own value and masks the rest", stored)
    for secret in ("123456", "98765", "7770001", "7770002"):
        check(all(secret not in str(item) for item in read), f"{secret} appears nowhere the analyst reads")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

after = ok(client.get("/vertex/graphs/g1"), "the administrator reads the graph again")
check({n["id"]: n["properties"]["salary"] for n in after["nodes"]} == {"p1": 123456, "p2": 98765},
      "the stored nodes keep the real values", after)
check(ok(client.get("/vertex/graphs/g1/timeline"), "admin timeline again")["count"] == 2,
      "the administrator's timeline is unchanged")

print(f"vertex masking: {passed} checks passed")
