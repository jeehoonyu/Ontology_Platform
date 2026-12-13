"""Listing ontology change sets reads their drafts' checksums, not their whole drafts.

`GET /ontology/change-sets` shows each change set with its draft revision's checksum. It
read each draft revision whole, manifest and all, one query per change set. It now reads the
id and checksum of every draft in batches of 500. Measured as the number of statements and
the high-water mark of the session's identity map, and checked against the change sets and
checksums written here (a draft in another project than its change set's is not shown), for an administrator and for a caller who sees one project.

Run from the repository root:  python oms/test_change_set_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'change_set_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import production_auth  # noqa: E402
from app.ontology_versioning import OntologyChangeSet, OntologyRevision  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 2_000
CEILING = CORPUS + 100
STATEMENT_CEILING = 10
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
client.post("/tenancy/organizations", json={"id": "versioning-org", "display_name": "Versioning Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "versioning-org", "display_name": project_id})


def project(index):
    return ok_projects[index % 2]


def stored_checksum(index):
    # Some change sets name a draft revision that no longer exists.
    return None if index % 40 == 0 else f"sha-{index:05d}"


def draft_project(index):
    # Some name a draft that sits in the other project; it is not this change set's draft.
    return project(index + 1) if index % 40 == 1 else project(index)


def checksum(index):
    return stored_checksum(index) if draft_project(index) == project(index) else None


with SessionLocal() as db:
    db.execute(OntologyRevision.__table__.insert(), [{
        "id": f"rev_{index:05d}", "project_id": draft_project(index), "revision": index, "status": "DRAFT",
        "manifest": {"object_types": [{"id": f"t{n}", "padding": "x" * 40} for n in range(20)]},
        "checksum": stored_checksum(index), "validation": {}, "created_by": "seed", "created_at": index,
    } for index in range(CORPUS) if stored_checksum(index)])
    db.execute(OntologyChangeSet.__table__.insert(), [{
        "id": f"cs_{index:05d}", "project_id": project(index), "title": f"Change {index}", "draft_revision_id": f"rev_{index:05d}",
        "status": "DRAFT", "changes": [], "diff": {}, "impact": {}, "validation": {}, "migration_plan": {},
        "created_by": "seed", "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.commit()


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/ontology/change-sets")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows, not every draft too", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not one per change set",
          statements.count)
    return [(row["id"], row["checksum"]) for row in response.json()]


newest_first = list(reversed(range(CORPUS)))
shown = listing("administrator")
check(shown == [(f"cs_{index:05d}", checksum(index)) for index in newest_first],
      "an administrator sees every change set with its draft's checksum, newest first", len(shown))
check(("cs_00040", None) in shown, "a change set whose draft no longer exists shows no checksum")
check(("cs_00041", None) in shown, "a change set naming another project's revision does not show its checksum")
ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="versioning-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(shown == [(f"cs_{index:05d}", checksum(index)) for index in newest_first if project(index) == "alpha"],
      "a one-project caller sees only that project's change sets", len(shown))

print(f"Change set list bounds verified: {passed} checks passed.")
