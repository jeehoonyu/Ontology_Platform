"""A GIS route reads points and link ends in batches instead of holding the type.

`POST /gis/route` loaded every object of the type and every link of the project as full
entities and kept a distance for every object, to run Dijkstra between two of them. It now
reads each object's point and each link's two ends as columns in batches, and keeps
distances only for the objects the search reaches. Measured as the high-water mark of the
session's identity map, and checked against a shortest path worked out here.

Run from the repository root:  python oms/test_gis_route_bounds.py
"""
import heapq
import math
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'gis_route_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
SIDE = 50
CEILING = 100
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



def stop_id(row, col):
    return f"s_{row:02d}_{col:02d}"


def point(row, col):
    # A slightly uneven grid, so the shortest path is not a tie.
    return [col * 0.01 + (row % 3) * 0.0007, row * 0.01 + (col % 5) * 0.0003]


points = {}
objects = []
for row in range(SIDE):
    for col in range(SIDE):
        properties = {"geometry": {"type": "Point", "coordinates": point(row, col)}}
        # A stop with no point is skipped by the route, as are its links.
        if (row, col) in {(10, 10), (20, 30)}:
            properties = {"geometry": {"type": "Polygon", "coordinates": []}}
        else:
            points[stop_id(row, col)] = tuple(point(row, col))
        objects.append({"id": stop_id(row, col), "project_id": "default", "object_type_id": "stop",
                        "properties": properties, "lineage": {}, "created_at": 1, "updated_at": 1})
objects.append({"id": "island", "project_id": "default", "object_type_id": "stop",
                "properties": {"geometry": {"type": "Point", "coordinates": [5, 5]}}, "lineage": {}, "created_at": 1, "updated_at": 1})
points["island"] = (5, 5)

links = []
for row in range(SIDE):
    for col in range(SIDE):
        if col + 1 < SIDE:
            links.append((stop_id(row, col), stop_id(row, col + 1), "road"))
        if row + 1 < SIDE:
            links.append((stop_id(row, col), stop_id(row + 1, col), "road" if (row + col) % 4 else "rail"))

with SessionLocal() as db:
    db.add(models.ObjectType(id="stop", project_id="default", display_name="Stop", description="",
                             properties={"geometry": {"type": "geometry"}}, created_at=0, updated_at=0))
    for link_type in ("road", "rail"):
        db.add(models.LinkType(id=link_type, project_id="default", display_name=link_type, description="",
                               source_object_type_id="stop", target_object_type_id="stop", cardinality="MANY_TO_MANY"))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), objects)
    db.execute(models.LinkInstance.__table__.insert(), [
        {"id": f"link_{index}", "project_id": "default", "link_type_id": link_type, "source_object_id": a,
         "target_object_id": b, "properties": {}, "created_at": 1}
        for index, (a, b, link_type) in enumerate(links)
    ])
    db.commit()


def shortest(start, end, link_type=None):
    """Dijkstra over every object, as the route used to run it."""
    adjacency = {object_id: [] for object_id in points}
    edges = 0
    for a, b, kind in links:
        if link_type and kind != link_type:
            continue
        if a in points and b in points:
            weight = runtime.haversine_distance_meters(points[a], points[b])
            adjacency[a].append((b, weight))
            adjacency[b].append((a, weight))
            edges += 1
    dist = {object_id: math.inf for object_id in points}
    prev = {}
    dist[start] = 0.0
    queue = [(0.0, start)]
    while queue:
        d, node = heapq.heappop(queue)
        if d > dist[node]:
            continue
        for neighbour, weight in adjacency[node]:
            if d + weight < dist[neighbour]:
                dist[neighbour] = d + weight
                prev[neighbour] = node
                heapq.heappush(queue, (d + weight, neighbour))
    if dist[end] == math.inf:
        return None, edges
    path = [end]
    while path[-1] != start:
        path.append(prev[path[-1]])
    return (list(reversed(path)), round(dist[end], 3)), edges


def route(start, end, link_type=None):
    body = {"object_type_id": "stop", "start_object_id": start, "end_object_id": end}
    if link_type:
        body["link_type_id"] = link_type
    with IdentityMapWatch() as watch:
        response = client.post("/gis/route", json=body)
    check(watch.peak <= CEILING, f"{start} to {end}: the route held at most {CEILING} rows", watch.peak)
    return response


for start, end, link_type in [(stop_id(0, 0), stop_id(SIDE - 1, SIDE - 1), None),
                              (stop_id(3, 40), stop_id(45, 2), None),
                              (stop_id(0, 0), stop_id(0, 30), "road")]:
    response = route(start, end, link_type)
    check(response.status_code == 200, f"{start} to {end}: the route answers", response.text[:300])
    result = response.json()
    (path, total), edges = shortest(start, end, link_type)
    check(result["reachable"] is True and result["path"] == path, f"{start} to {end}: the shortest path", result.get("path", [])[:6])
    check(result["total_distance_m"] == total and result["hops"] == len(path) - 1, f"{start} to {end}: the distance", result)
    check(result["edges"] == edges, f"{start} to {end}: every usable link is counted", (result["edges"], edges))

island = route(stop_id(0, 0), "island").json()
check(island == {"reachable": False, "edges": shortest(stop_id(0, 0), "island")[1], "path": [], "total_distance_m": None},
      "an unconnected stop is unreachable", island)
same = route(stop_id(5, 5), stop_id(5, 5)).json()
check(same["reachable"] and same["path"] == [stop_id(5, 5)] and same["hops"] == 0, "a route to itself has no hops", same)
check(route(stop_id(0, 0), "nowhere").status_code == 404, "an unknown end is not found")
check(route("nowhere", stop_id(0, 0)).status_code == 404, "an unknown start is not found")

print(f"GIS route bounds verified: {passed} checks passed.")
