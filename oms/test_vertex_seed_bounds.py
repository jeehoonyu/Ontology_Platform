"""A Vertex graph's seeds are read in batches.

`POST /vertex/graphs` read each seed object with a query of its own, and a graph may be built
from any number of seeds; executing a template read each parameter's object twice. Seeds are
now read 500 ids a query, and a template's seeds once. Measured as the number of statements,
and checked against the graph and the refusals worked out here.

Run from the repository root:  python oms/test_vertex_seed_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'vertex_seed_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
SEEDS = 1_200
STATEMENT_CEILING = 40
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


with SessionLocal() as db:
    db.execute(models.ObjectType.__table__.insert(), [
        {"id": type_id, "project_id": project, "display_name": type_id, "description": None, "properties": {},
         "created_at": 1, "updated_at": 1}
        for type_id, project in (("node", "default"), ("gauge", "default"), ("other_node", "other"))])
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"n_{n:05d}", "project_id": "default", "object_type_id": "gauge" if n % 5 == 0 else "node",
         "properties": {"name": f"Node {n}", "rank": n}, "created_at": 1, "updated_at": 1}
        for n in range(SEEDS)] + [
        {"id": "foreign", "project_id": "other", "object_type_id": "other_node", "properties": {}, "created_at": 1, "updated_at": 1}])
    db.commit()

# Reversed, with duplicates: the graph keeps the first of each, in the order given.
seeds = [f"n_{n:05d}" for n in reversed(range(SEEDS))] + ["n_00003", "n_00007"]
with StatementCount() as counter:
    response = client.post("/vertex/graphs", json={"id": "g_seeds", "display_name": "Seeds", "seed_object_ids": seeds,
                                                   "layout_type": "grid"})
check(response.status_code == 200, "build a graph from many seeds", response.text[:300])
check(counter.count <= STATEMENT_CEILING, f"{SEEDS} seeds cost {counter.count} statements")
graph = response.json()
check(graph["seed_object_ids"] == seeds[:SEEDS], "the graph keeps its seeds, deduplicated, in order")
check([node["id"] for node in graph["nodes"]] == seeds[:SEEDS], "one node a seed, in order")
check(all(node["is_seed"] for node in graph["nodes"]), "every node is a seed")
first = graph["nodes"][0]
check(first["object_type_id"] == "node" and first["properties"]["rank"] == SEEDS - 1, first)
check(graph["project_id"] == "default", graph["project_id"])

# Refusals: the first seed that cannot be read refuses, as before.
response = client.post("/vertex/graphs", json={"display_name": "Missing", "seed_object_ids": ["n_00001", "ghost", "also_ghost"]})
check(response.status_code == 404 and response.json()["detail"] == "Seed object 'ghost' not found", response.text)
response = client.post("/vertex/graphs", json={"display_name": "Spans", "seed_object_ids": ["n_00001", "foreign"]})
check(response.status_code == 422, "seeds that span projects", response.text)
response = client.post("/vertex/graphs", json={"display_name": "Foreign", "seed_object_ids": ["n_00001", "foreign"],
                                               "project_id": "default"})
check(response.status_code == 409, "a seed outside the named project", response.text)
response = client.post("/vertex/graphs", json={"display_name": "Empty", "seed_object_ids": []})
check(response.status_code == 200 and response.json()["nodes"] == [], response.text[:200])

# A template's object parameters.
template = client.post("/vertex/templates", json={
    "display_name": "Pair", "project_id": "default",
    "object_params": [{"name": "left", "object_type_id": "node"}, {"name": "right", "object_type_id": "gauge"},
                      {"name": "again", "object_type_id": "node"}],
    "search_arounds": [],
})
check(template.status_code == 200, "create a template", template.text[:300])
tid = template.json()["id"]
with StatementCount() as counter:
    run = client.post(f"/vertex/templates/{tid}/execute",
                      json={"object_param_values": {"left": "n_00001", "right": "n_00010", "again": "n_00001"}})
check(run.status_code == 200, "execute the template", run.text[:300])
check([node["id"] for node in run.json()["nodes"]] == ["n_00001", "n_00010"], run.json()["nodes"])
check(run.json()["seed_object_ids"] == ["n_00001", "n_00010"], run.json()["seed_object_ids"])
check(counter.count <= STATEMENT_CEILING, f"the template cost {counter.count} statements")
response = client.post(f"/vertex/templates/{tid}/execute",
                       json={"object_param_values": {"left": "n_00001", "right": "n_00002", "again": "ghost"}})
check(response.status_code == 422 and "is not of type 'gauge'" in response.json()["detail"], response.text)
response = client.post(f"/vertex/templates/{tid}/execute",
                       json={"object_param_values": {"left": "ghost", "right": "n_00002"}})
check(response.status_code == 404 and response.json()["detail"] == "Object 'ghost' for param 'left' not found", response.text)
response = client.post(f"/vertex/templates/{tid}/execute",
                       json={"object_param_values": {"left": "n_00001", "right": "n_00010"}})
check(response.status_code == 422 and response.json()["detail"] == "Missing object param value for 'again'", response.text)
response = client.post(f"/vertex/templates/{tid}/execute",
                       json={"object_param_values": {"left": "foreign", "right": "n_00010", "again": "n_00001"}})
check(response.status_code == 422 and response.json()["detail"] == "Object 'foreign' is not of type 'node' required by param 'left'",
      "a parameter of another type", response.text)

print(f"vertex seed bounds: {passed} checks passed")
