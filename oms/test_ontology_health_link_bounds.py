"""An ontology health run counts orphan links and cardinality in SQL.

The run read every object id of the project into a set and every link of the project as a
full entity, then grouped the links by type in Python, to find links that point at missing
objects and link types whose cardinality is broken. Each check needs only counts per link
type, so the run now asks SQL for them. Measured as the high-water mark of the session's
identity map, and checked against the old algorithm worked out here from the corpus. The
old algorithm never checked MANY_TO_ONE, which the write path enforces (one target per
source), nor links whose ends are of the wrong types; both are counted now.

Run from the repository root:  python oms/test_ontology_health_link_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ontology_health_links.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from collections import Counter, defaultdict  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
PER_LINK_TYPE = 1_200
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



CARDINALITY = {"pump_feeds": "ONE_TO_ONE", "pump_serves": "ONE_TO_MANY", "pump_near": "MANY_TO_MANY",
               "tank_holds": "ONE_TO_ONE", "pump_owner": "MANY_TO_ONE"}
ENDS = {"pump_feeds": ("pump", "valve"), "pump_serves": ("pump", "valve"), "pump_near": ("pump", "valve"),
        "tank_holds": ("tank", "valve"), "pump_owner": ("pump", "valve")}
links = []
with SessionLocal() as db:
    for type_id in ("pump", "valve", "tank"):
        db.add(models.ObjectType(id=type_id, project_id="default", display_name=type_id.title(), description="",
                                 properties={"code": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": f"{type_id}_{index}", "project_id": "default", "object_type_id": type_id, "properties": {"code": "x"},
         "lineage": {}, "created_at": 2_000_000_000, "updated_at": 2_000_000_000}
        for type_id in ("pump", "valve", "tank") for index in range(800)
    ])
    for link_id, cardinality in CARDINALITY.items():
        source, target = ENDS[link_id]
        db.add(models.LinkType(id=link_id, project_id="default", display_name=link_id, description="",
                               source_object_type_id=source, target_object_type_id=target, cardinality=cardinality))
    db.commit()
    for link_id in CARDINALITY:
        source_type = ENDS[link_id][0]
        for index in range(PER_LINK_TYPE):
            source = f"{source_type}_{index % 600}"
            # Every fiftieth link points at an object that does not exist.
            target = f"ghost_{index}" if index % 50 == 0 else f"valve_{(index * 7) % 700}"
            links.append({"id": f"{link_id}_{index}", "project_id": "default", "link_type_id": link_id,
                          "source_object_id": source, "target_object_id": target, "properties": {}, "created_at": 1})
            if index % 90 == 0:
                links.append({"id": f"{link_id}_{index}_again", "project_id": "default", "link_type_id": link_id,
                              "source_object_id": source, "target_object_id": target, "properties": {}, "created_at": 1})
    # Links whose ends are of the wrong types: a tank where a pump belongs, a pump where a valve does.
    links.extend({"id": f"pump_near_wrong_{index}", "project_id": "default", "link_type_id": "pump_near",
                  "source_object_id": f"tank_{index}", "target_object_id": f"valve_{index}", "properties": {}, "created_at": 1}
                 for index in range(7))
    links.extend({"id": f"tank_holds_wrong_{index}", "project_id": "default", "link_type_id": "tank_holds",
                  "source_object_id": f"tank_{700 + index}", "target_object_id": f"pump_{700 + index}", "properties": {}, "created_at": 1}
                 for index in range(3))
    # Another project's links, and a link from this project to an object only that project holds.
    db.execute(models.ObjectInstance.__table__.insert(), [
        {"id": "elsewhere_1", "project_id": "other", "object_type_id": "pump", "properties": {}, "lineage": {},
         "created_at": 2_000_000_000, "updated_at": 2_000_000_000}])
    links.append({"id": "cross_project", "project_id": "default", "link_type_id": "pump_near",
                  "source_object_id": "pump_1", "target_object_id": "elsewhere_1", "properties": {}, "created_at": 1})
    foreign = [{"id": f"other_{index}", "project_id": "other", "link_type_id": "pump_feeds",
                "source_object_id": "pump_1", "target_object_id": "ghost", "properties": {}, "created_at": 1}
               for index in range(50)]
    # Orphans arise when an object is removed under a link; the foreign keys would refuse
    # them on insert, so they are switched off for this one write.
    db.commit()
    db.execute(text("PRAGMA foreign_keys=OFF"))
    db.execute(models.LinkInstance.__table__.insert(), links + foreign)
    db.commit()
    db.execute(text("PRAGMA foreign_keys=ON"))
    object_ids = {row[0] for row in db.query(models.ObjectInstance.id).filter(models.ObjectInstance.project_id == "default")}


def expected(scope):
    """The old algorithm, over the links of the default project whose type is in scope."""
    rows = [row for row in links if row["link_type_id"] in scope]
    orphans = [row["id"] for row in rows if row["source_object_id"] not in object_ids or row["target_object_id"] not in object_ids]
    by_link = defaultdict(list)
    for row in rows:
        by_link[row["link_type_id"]].append(row)
    violations = {}
    for link_id in scope:
        group = by_link.get(link_id, [])
        count = len(group) - len({(row["source_object_id"], row["target_object_id"]) for row in group})
        if CARDINALITY[link_id] == "ONE_TO_ONE":
            count += sum(value - 1 for value in Counter(row["source_object_id"] for row in group).values() if value > 1)
            count += sum(value - 1 for value in Counter(row["target_object_id"] for row in group).values() if value > 1)
        elif CARDINALITY[link_id] == "ONE_TO_MANY":
            count += sum(value - 1 for value in Counter(row["target_object_id"] for row in group).values() if value > 1)
        elif CARDINALITY[link_id] == "MANY_TO_ONE":
            count += sum(value - 1 for value in Counter(row["source_object_id"] for row in group).values() if value > 1)
        if count:
            violations[link_id] = count
    # A link of present objects whose ends are not the link type's end types.
    types = {f"{type_id}_{index}": type_id for type_id in ("pump", "valve", "tank") for index in range(800)}
    mismatched = Counter(row["link_type_id"] for row in rows
                         if row["source_object_id"] in object_ids and row["target_object_id"] in object_ids
                         and (types.get(row["source_object_id"]), types.get(row["target_object_id"])) != ENDS[row["link_type_id"]])
    return len(rows), orphans, violations, dict(mismatched)


def run(body, label, scope):
    with IdentityMapWatch() as watch:
        response = client.post("/ontology/health/run", json=body)
    check(response.status_code == 200, f"{label}: the run answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: the run held at most {CEILING} rows, not every link", watch.peak)
    result = response.json()
    total, orphans, violations, mismatched = expected(scope)
    check(result["metrics"]["links"] == total, f"{label}: every link in scope is counted", result["metrics"])
    orphan = next((f for f in result["findings"] if f["code"] == "ORPHAN_LINK_INSTANCE"), None)
    check(orphan is not None and orphan["count"] == len(orphans), f"{label}: orphan links are counted", orphan)
    check(orphan["resource_id"] in orphans, f"{label}: the finding names an orphan link", orphan)
    check(f"{len(orphans)} orphan link instances" in orphan["detail"], f"{label}: the detail gives the count", orphan)
    found = {f["resource_id"]: f["count"] for f in result["findings"] if f["code"] == "CARDINALITY_VIOLATION"}
    check(found == violations, f"{label}: cardinality violations match per link type", (found, violations))
    wrong_ends = {f["resource_id"]: f["count"] for f in result["findings"] if f["code"] == "LINK_END_TYPE_MISMATCH"}
    check(wrong_ends == mismatched, f"{label}: links joining the wrong types are counted per link type", (wrong_ends, mismatched))
    return result


everything = run({"project_id": "default"}, "whole project", list(CARDINALITY))
check(everything["metrics"]["links"] > 5 * PER_LINK_TYPE, "the corpus is large enough to matter", everything["metrics"])
check(len(expected(list(CARDINALITY))[2]) == 5, "every link type in the corpus has violations to find")
check(expected(list(CARDINALITY))[2]["pump_owner"] > 0, "including a many-to-one type, whose sources may each hold one target")
check(expected(list(CARDINALITY))[3] == {"pump_near": 7, "tank_holds": 3}, "and the corpus has links joining the wrong types")
run({"project_id": "default", "object_type_id": "tank"}, "one type", ["tank_holds"])

print(f"ontology health link bounds: {passed} checks passed")
