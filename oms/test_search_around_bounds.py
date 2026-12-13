"""Search-around reads only the links that touch each hop and looks neighbours up in batches.

`POST /object-sets/search-around` read every link of the project as a full entity on every
hop, then looked each neighbour up with a query of its own, so one search cost the whole
link table per hop plus a query per edge. Each hop now asks SQL for the links that touch
the frontier, as three columns, and for its neighbours in one batch. Measured as the
high-water mark of the session's identity map and the number of statements, and checked
against the old walk worked out here.

Run from the repository root:  python oms/test_search_around_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'search_around_bounds.db')}"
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


def walk(seeds, direction="both", depth=1, link_type=None, target_type=None):
    """The old walk: every link each hop, each neighbour looked up alone."""
    frontier, visited, node_ids, edge_ids = set(seeds), set(seeds), set(seeds), set()
    for _ in range(max(1, min(depth, 6))):
        if not frontier:
            break
        following = set()
        for link_id, kind, source, target in links:
            if link_type and kind != link_type:
                continue
            candidates = []
            if direction in {"outgoing", "both"} and source in frontier:
                candidates.append(target)
            if direction in {"incoming", "both"} and target in frontier:
                candidates.append(source)
            for neighbour in candidates:
                if neighbour not in types or (target_type and types[neighbour] != target_type):
                    continue
                edge_ids.add(link_id)
                node_ids.update((source, target))
                if neighbour not in visited:
                    following.add(neighbour)
        visited.update(following)
        frontier = following
    return node_ids & set(types), edge_ids


CASES = [
    {"object_ids": ["n_10"], "depth": 1},
    {"object_ids": ["n_10"], "depth": 3},
    {"object_ids": ["n_10", "n_400"], "depth": 4, "direction": "outgoing"},
    {"object_ids": ["n_900"], "depth": 3, "direction": "incoming"},
    {"object_ids": ["n_12"], "depth": 5, "link_type_id": "child"},
    {"object_ids": ["n_18"], "depth": 3, "target_object_type_id": "gauge"},
    {"object_ids": ["n_4"], "depth": 2},
]
for body in CASES:
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.post("/object-sets/search-around", json=body)
    label = str(body)
    check(response.status_code == 200, f"{label}: answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not the link table", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not one per edge", statements.count)
    result = response.json()
    nodes, edges = walk(body["object_ids"], body.get("direction", "both"), body["depth"],
                        body.get("link_type_id"), body.get("target_object_type_id"))
    check({node["id"] for node in result["nodes"]} == nodes, f"{label}: the same nodes as the old walk",
          sorted({node["id"] for node in result["nodes"]} ^ nodes)[:6])
    check({edge["id"] for edge in result["edges"]} == edges, f"{label}: the same edges as the old walk",
          sorted({edge["id"] for edge in result["edges"]} ^ edges)[:6])

check(len(walk(["n_10"], depth=3)[1]) > 10, "the walks reach past the seeds")
check("dangling" not in walk(["n_4"], depth=2)[1], "a link to a missing object is skipped")

print(f"Search-around bounds verified: {passed} checks passed.")
