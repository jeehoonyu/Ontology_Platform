import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'entity_candidate_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.decision_intelligence import EntityCandidate, EntityResolutionJob  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CANDIDATES = 1_000
OBJECTS = 1_500
CEILING = 3_000
STATEMENT_CEILING = 15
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


ok_projects = ("alpha", "beta")
client.post("/tenancy/organizations", json={"id": "entity-org", "display_name": "Entity Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "entity-org", "display_name": project_id})

"""A job's candidate list reads the candidates' objects in batches, not one `db.get` per object.

CANDIDATES candidates each name three objects. Some names point at an object filed in another
project, which is not shown, and some at an object that does not exist.
"""

client.get("/entity-resolution/jobs")  # creates the decision tables
with SessionLocal() as db:
    for project_id in ok_projects:
        db.add(models.ObjectType(id=f"person_{project_id}", project_id=project_id, display_name="Person", description="",
                                 properties={"name": {"type": "string"}}, created_at=0, updated_at=0))
    db.commit()
    objects = [{"id": f"obj_{index:05d}", "project_id": "alpha", "object_type_id": "person_alpha",
                "properties": {"name": f"n{index}"}, "source_asset_id": None, "materialization_id": None,
                "is_active": True, "retired_at": None, "lineage": {}, "created_at": index, "updated_at": index}
               for index in range(OBJECTS)]
    objects += [{"id": f"beta_{index:05d}", "project_id": "beta", "object_type_id": "person_beta",
                 "properties": {"name": f"b{index}"}, "source_asset_id": None, "materialization_id": None,
                 "is_active": True, "retired_at": None, "lineage": {}, "created_at": index, "updated_at": index}
                for index in range(100)]
    db.execute(models.ObjectInstance.__table__.insert(), objects)
    db.execute(EntityResolutionJob.__table__.insert(), [{
        "id": "job_alpha", "project_id": "alpha", "object_type_id": "person_alpha", "fields": ["name"],
        "status": "COMPLETED", "created_at": 0, "completed_at": 1, "candidate_count": CANDIDATES}])
    candidates, expected = [], {}
    for index in range(CANDIDATES):
        names = [f"obj_{index % OBJECTS:05d}", f"obj_{(index * 7 + 1) % OBJECTS:05d}"]
        if index % 4 == 0:
            names.append(f"beta_{index % 100:05d}")  # another project's object: not shown
        elif index % 4 == 1:
            names.append("obj_missing")  # no such object
        else:
            names.append(f"obj_{(index * 13 + 5) % OBJECTS:05d}")
        candidate_id = f"cand_{index:05d}"
        candidates.append({"id": candidate_id, "project_id": "alpha", "job_id": "job_alpha", "object_type_id": "person_alpha",
                           "object_ids": names, "score": 10_000 - index, "reasons": [], "status": "PENDING",
                           "merged_object_id": None, "created_at": index, "decided_at": None})
        expected[candidate_id] = [name for name in names if name.startswith("obj_") and name != "obj_missing"]
    db.execute(EntityCandidate.__table__.insert(), candidates)
    db.commit()


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/entity-resolution/jobs/job_alpha/candidates")
    check(response.status_code == 200, f"{label} list responds", response.text)
    body = response.json()
    print(f"{label}: {len(body['candidates'])} candidates, {statements.count} statements, identity-map peak {watch.peak}")
    check([c["id"] for c in body["candidates"]] == [f"cand_{index:05d}" for index in range(CANDIDATES)],
          f"{label} lists every candidate, highest score first", len(body["candidates"]))
    for candidate in body["candidates"]:
        check([obj["id"] for obj in candidate["objects"]] == expected[candidate["id"]],
              f"{label} objects of {candidate['id']}", candidate["objects"])
    sample = body["candidates"][2]["objects"][0]
    check(sample["properties"] == {"name": "n2"}, f"{label} object properties", sample)
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)


listing("admin")
ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="entity-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"Entity candidate list bounds verified: {passed} checks passed.")
