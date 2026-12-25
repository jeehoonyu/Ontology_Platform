"""The unbounded-read scan sees the write paths (R10 of GOAL_REPAIR_2026-08-23).

`audit_query_bounds` counted call sites of two read primitives, so a mutating
route that loaded a whole table, project or object type before writing was
outside it: the ceiling recorded 0 while `POST /interfaces/{id}/query-objects`
loaded every instance of every implementer and sliced afterwards. These build
the shapes the widened scan must catch and the shapes it must leave alone, then
check the live tree against the committed ceiling.
"""
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit_query_bounds as audit  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def scan(source: str):
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "fixture.py").write_text(textwrap.dedent(source), encoding="utf-8")
        return audit.write_path_reads(Path(folder))


def lines(sites):
    return sorted(int(site["line"]) for site in sites)


# --- what must be counted ---------------------------------------------------

sites = scan('''
    @router.post("/things")
    def create(db):
        rows = db.query(models.Thing).filter(models.Thing.project_id == "p").all()
        return rows
''')
check(lines(sites) == [4], "a project-wide read in a POST handler is counted", sites)
check(sites[0]["route"] == "create" and sites[0]["models"] == ["Thing"],
      "the site names its route and model", sites)

for method in ("put", "patch", "delete"):
    found = scan(f'''
        @router.{method}("/things")
        def change(db):
            return db.query(Thing).all()
    ''')
    check(len(found) == 1, f"an unfiltered read in a {method.upper()} handler is counted", found)

sites = scan('''
    def _load(db, project_id):
        return db.query(models.Thing).filter(models.Thing.project_id == project_id).all()

    @router.post("/things/rebuild")
    def rebuild(db, project_id):
        return _load(db, project_id)
''')
check(lines(sites) == [3], "a helper the mutating route calls is a write path too", sites)
check(sites[0]["function"] == "_load" and sites[0]["route"] == "rebuild",
      "and it is named with the route that reaches it", sites)

sites = scan('''
    @router.post("/interfaces/{id}/query-objects")
    def query(db, type_id, allowed):
        return db.query(models.ObjectInstance).filter(
            models.ObjectInstance.object_type_id == type_id,
            models.ObjectInstance.project_id.in_(allowed),
        ).all()
''')
check(len(sites) == 1, "every instance of an object type is counted: the type is breadth", sites)

sites = scan('''
    @router.post("/things")
    def create(db):
        q = db.query(models.Thing)
        q = q.filter(models.Thing.status == "ACTIVE")
        return q.all()
''')
check(len(sites) == 1, "a query built over several assignments is followed to its root", sites)

sites = scan('''
    @router.post("/things")
    def create(db):
        return db.execute(select(models.Thing).where(models.Thing.project_id == "p")).scalars().all()
''')
check(len(sites) == 1, "a 2.0-style select is read as a query", sites)

# --- what must NOT be counted -----------------------------------------------

quiet = scan('''
    @router.get("/things")
    def listing(db):
        return db.query(models.Thing).all()

    def unrelated(db):
        return db.query(models.Thing).all()
''')
check(quiet == [], "a GET handler, and a helper no write path calls, are not write paths", quiet)

quiet = scan('''
    @router.post("/things")
    def bounded(db, thing_id, ids, type_id):
        a = db.query(models.Thing).filter(models.Thing.project_id == "p").limit(50).all()
        b = db.query(models.Thing).filter(models.Thing.parent_id == thing_id).all()
        c = db.query(models.Thing).filter(models.Thing.id.in_(ids)).all()
        d = db.query(models.Thing.kind, func.count()).group_by(models.Thing.kind).all()
        e = db.query(models.Property).filter(models.Property.object_type_id == type_id).all()
        for start in range(0, len(ids), 500):
            f = db.query(column.class_).filter(column.in_(ids[start:start + 500])).all()
        g = db.query(models.Thing).filter_by(owner_id=thing_id).all()
        h = [row for row in some_list.all()]
        return a, b, c, d, e, f, g, h
''')
check(quiet == [], "a limit, a parent id, an id list, a grouping, a type's own schema, "
      "a chunked batch and a non-query are all bounded", quiet)

quiet = scan('''
    @router.post("/things")
    def streamed(db):
        for row in db.query(models.ObjectInstance).yield_per(500):
            pass
        return db.query(models.Thing).execution_options(yield_per=100).all()
''')
check(quiet == [], "a streamed read is bounded in memory", quiet)

sites = scan('''
    @router.post("/things")
    def create(db, ids):
        q = db.query(models.Thing)
        q = q.filter(models.Thing.id.in_(ids))
        return q.all()
''')
check(sites == [], "a predicate added by a later assignment still narrows the query", sites)

# --- the ratchet ------------------------------------------------------------

original_baseline = audit.BASELINE
original_measure = audit.measure
with tempfile.TemporaryDirectory() as folder:
    try:
        audit.BASELINE = Path(folder, "baseline.json")
        reading = original_measure()
        live = reading["write_path_unbounded_reads"]

        def over():
            return {**reading, "write_path_unbounded_reads": live + 1,
                    "write_path_sites": reading["write_path_sites"] + [
                        {"module": "new.py", "line": 1, "function": "f", "route": "f", "models": []}]}

        audit.BASELINE.write_text(json.dumps({"unbounded_call_sites_ceiling": 0}), encoding="utf-8")
        argv = sys.argv[:]
        sys.argv = ["audit_query_bounds.py"]
        check(audit.main() == 1, "a baseline with no write-path ceiling does not pass", None)

        audit.BASELINE.write_text(json.dumps({
            "unbounded_call_sites_ceiling": 0,
            "write_path_unbounded_reads_ceiling": live,
        }), encoding="utf-8")
        audit.measure = lambda: reading
        check(audit.main() == 0, "the live count at its ceiling passes", live)
        audit.measure = over
        check(audit.main() == 1, "one more unbounded read on a write path fails the build", live + 1)
    finally:
        sys.argv = argv
        audit.BASELINE = original_baseline
        audit.measure = original_measure

# --- the live tree -----------------------------------------------------------

committed = json.loads(audit.BASELINE.read_text(encoding="utf-8"))
ceiling = committed.get("write_path_unbounded_reads_ceiling")
check(isinstance(ceiling, int), "the committed baseline records a write-path ceiling", committed)
live_sites = audit.write_path_reads()
check(len(live_sites) <= ceiling, "the tree is within its write-path ceiling", (len(live_sites), ceiling))
check(len(live_sites) > 0, "the scan finds the reads it was built for, so it is not measuring nothing",
      len(live_sites))

named = {(site["module"], site["function"]) for site in live_sites}
for module, function in (("ontology_interfaces_ops.py", "query_objects"),
                         ("system_hardening.py", "import_project")):
    check((module, function) not in named,
          f"{module}:{function} no longer reads a whole table on its write path", live_sites)

print(f"Query bounds on write paths verified: {passed} assertions passed "
      f"({len(live_sites)} unbounded write-path reads, ceiling {ceiling}).")
