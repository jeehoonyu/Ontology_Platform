"""Sentinel's neighbourhood and path walks read only the links that touch each hop.

`POST /graph/neighbors`, `POST /graph/shortest-path` and every case graph, timeline and
report loaded every link the caller could see as a full entity before walking a single
hop, so one neighbourhood cost the whole link table. Each hop now asks SQL for the links
that touch the frontier, as three columns in batches. Measured as the high-water mark of
the session's identity map and the number of statements, and checked against the old walks
worked out here.

Run from the repository root:  python oms/test_sentinel_graph_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'sentinel_graph_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 200
STATEMENT_CEILING = 40
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False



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


types = {f"n_{index}": ("gauge" if index % 9 == 0 else "node") for index in range(CORPUS)}
links = []
for index in range(CORPUS - 1):
    links.append((f"chain_{index}", "next", f"n_{index}", f"n_{index + 1}"))
for index in range(1, CORPUS // 2):
    links.append((f"tree_{index}", "child", f"n_{index}", f"n_{2 * index}"))
# A link to an object that is gone, which the walk skips.
links.append(("dangling", "next", "n_5", "ghost"))

with SessionLocal() as db:
    for type_id in ("node", "gauge"):
        db.add(models.ObjectType(id=type_id, project_id="default", display_name=type_id, description="",
                                 properties={}, created_at=0, updated_at=0))
    for link_type in ("next", "child"):
        db.add(models.LinkType(id=link_type, project_id="default", display_name=link_type, description="",
                               source_object_type_id="node", target_object_type_id="node", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": object_id, "project_id": "default", "object_type_id": type_id, "properties": {"n": object_id},
         "lineage": {}, "created_at": 1, "updated_at": 1}
        for object_id, type_id in types.items()
    ])
    db.commit()
    db.execute(text("PRAGMA foreign_keys=OFF"))
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": link_id, "project_id": "default", "link_type_id": link_type, "source_object_id": source,
         "target_object_id": target, "properties": {}, "created_at": 1}
        for link_id, link_type, source, target in links
    ])
    db.commit()
    db.execute(text("PRAGMA foreign_keys=ON"))


from app import domain_sentinel  # noqa: E402

# The local test caller reaches every project, so the routes walk unscoped, where a link to a
# missing object is still followed. The scoped walk, where both ends must be visible, is
# checked by calling the walks with the caller's projects.
SCOPED = False


def usable(source, target):
    """Whether the old walk could follow a link: in scope, both ends had to exist."""
    return not SCOPED or (source in types and target in types)


def old_neighbours(start, depth):
    """The old neighbourhood: the whole link table read, then a breadth-first walk."""
    adjacency = {}
    for link_id, _, source, target in links:
        if usable(source, target):
            adjacency.setdefault(source, []).append((target, link_id))
            adjacency.setdefault(target, []).append((source, link_id))
    seen, queue, edge_ids = {start}, [(start, 0)], set()
    while queue:
        current, level = queue.pop(0)
        if level >= depth:
            continue
        for neighbour, link_id in adjacency.get(current, []):
            edge_ids.add(link_id)
            if neighbour not in seen:
                seen.add(neighbour)
                queue.append((neighbour, level + 1))
    return seen & set(types), edge_ids


def shortest_length(source, target, max_depth):
    """How many hops the old walk's path took, or None when it found none."""
    adjacency = {}
    for link_id, _, a, b in links:
        if usable(a, b):
            adjacency.setdefault(a, []).append(b)
            adjacency.setdefault(b, []).append(a)
    seen, queue = {source}, [(source, 1)]
    while queue:
        current, length = queue.pop(0)
        if current == target:
            return length - 1
        if length > max_depth:
            continue
        for neighbour in adjacency.get(current, []):
            if neighbour not in seen:
                seen.add(neighbour)
                queue.append((neighbour, length + 1))
    return None


ends = {link_id: (source, target) for link_id, _, source, target in links}

for start, depth in (("n_10", 1), ("n_10", 3), ("n_4", 2), ("n_900", 4), ("n_2999", 5), ("n_0", 0)):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post("/graph/neighbors", json={"object_id": start, "depth": depth})
    label = f"neighbours of {start} to depth {depth}"
    check(response.status_code == 200, f"{label}: answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the link table", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    nodes, edges = old_neighbours(start, depth)
    check({node["id"] for node in body["nodes"]} == nodes, f"{label}: the same nodes as the old walk",
          sorted({node["id"] for node in body["nodes"]} ^ nodes)[:6])
    check({edge["id"] for edge in body["edges"]} == edges, f"{label}: the same edges as the old walk",
          sorted({edge["id"] for edge in body["edges"]} ^ edges)[:6])
    check(all((edge["source_object_id"], edge["target_object_id"]) == ends[edge["id"]] for edge in body["edges"]),
          f"{label}: each edge keeps its ends")

for source, target, max_depth in (("n_1", "n_8", 6), ("n_3", "n_40", 6), ("n_100", "n_7", 8), ("n_7", "n_7", 6),
                                  ("n_1", "n_2999", 4), ("n_1500", "n_1510", 12)):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post("/graph/shortest-path", json={"source_id": source, "target_id": target,
                                                             "max_depth": max_depth})
    label = f"path {source} to {target} within {max_depth}"
    check(response.status_code == 200, f"{label}: answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the link table", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements", statements.count)
    expected = shortest_length(source, target, max_depth)
    check(body["found"] == (expected is not None), f"{label}: found exactly when the old walk did", body["found"])
    if expected is None:
        continue
    path = body["object_ids"]
    check(len(path) - 1 == expected and path[0] == source and path[-1] == target,
          f"{label}: a path as short as the old walk's", path)
    check([node["id"] for node in body["nodes"]] == path, f"{label}: the nodes follow the path")
    check(len(body["edges"]) == len(path) - 1 and all(
        {edge["source_object_id"], edge["target_object_id"]} == {path[index], path[index + 1]}
        for index, edge in enumerate(body["edges"])), f"{label}: each edge joins two steps of the path", body["edges"])

SCOPED = True
for start, depth in (("n_4", 2), ("n_10", 3)):
    with SessionLocal() as db, IdentityMapWatch() as watch:
        body = domain_sentinel.graph_neighbors(db, object_id=start, depth=depth, projects={"default"})
    label = f"scoped neighbours of {start} to depth {depth}"
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    nodes, edges = old_neighbours(start, depth)
    check({node["id"] for node in body["nodes"]} == nodes, f"{label}: the same nodes as the old walk")
    check({edge["id"] for edge in body["edges"]} == edges, f"{label}: the same edges, the dangling one left out",
          sorted({edge["id"] for edge in body["edges"]} ^ edges)[:6])
with SessionLocal() as db:
    check(domain_sentinel.graph_neighbors(db, object_id="n_4", depth=2, projects={"elsewhere"}) == {"nodes": [], "edges": []},
          "another project's caller sees nothing")
    path = domain_sentinel.shortest_path(db, source_id="n_1", target_id="n_8", projects={"default"})
    check(path["found"] and len(path["object_ids"]) - 1 == shortest_length("n_1", "n_8", 6), "a scoped path is as short", path)

print(f"Sentinel graph bounds verified: {passed} checks passed.")
