"""Listing ontology packages counts their versions and installations in a few queries.

`GET /ontology-packages` shows each package with its number of versions, its number of active
installations and what the caller may do in its owning project. It ran two counts and a
permission lookup per package. It now counts versions and active installations grouped by
package, 500 packages at a time, and looks each owning project's permissions up once.
Measured as the number of statements and the high-water mark of the session's identity map,
and checked against the counts written here, for an administrator and for a caller who sees
one project.

Run from the repository root:  python oms/test_package_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'package_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import production_auth  # noqa: E402
from app.ontology_packages import OntologyPackage, OntologyPackageInstallation, OntologyPackageVersion  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 1_500
CEILING = CORPUS + 100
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
client.post("/tenancy/organizations", json={"id": "package-org", "display_name": "Package Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "package-org", "display_name": project_id})


def project(index):
    return ok_projects[index % 2]


def version_count(index):
    return index % 3


def active_count(index):
    return index % 4 // 2


with SessionLocal() as db:
    db.execute(OntologyPackage.__table__.insert(), [{
        "id": f"pkg_{index:05d}", "organization_id": "package-org", "owning_project_id": project(index),
        "display_name": f"Package {index}", "status": "PUBLISHED", "created_by": "seed", "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.execute(OntologyPackageVersion.__table__.insert(), [{
        "id": f"ver_{index:05d}_{n}", "package_id": f"pkg_{index:05d}", "version": f"1.{n}.0", "status": "PUBLISHED",
        "manifest": {"padding": "x" * 60}, "checksum": f"c{index}{n}", "validation": {}, "author": "seed", "created_at": n,
    } for index in range(CORPUS) for n in range(version_count(index))])
    # Active installations, and one rolled back for every package, which is not counted.
    db.execute(OntologyPackageInstallation.__table__.insert(), [{
        "id": f"inst_{index:05d}_{n}", "package_id": f"pkg_{index:05d}", "package_version_id": "v", "version": "1.0.0",
        "target_project_id": project(index), "namespace": f"ns{n}", "status": "ACTIVE" if n < active_count(index) else "ROLLED_BACK",
        "installed_resources": [], "prior_state": [], "installed_by": "seed", "installed_at": n,
    } for index in range(CORPUS) for n in range(active_count(index) + 1)])
    db.commit()


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/ontology-packages")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not three per package",
          statements.count)
    return [(row["id"], row["version_count"], row["active_installations"], row["permissions"]) for row in response.json()]


newest_first = list(reversed(range(CORPUS)))
shown = listing("administrator")
check([row[:3] for row in shown] == [(f"pkg_{index:05d}", version_count(index), active_count(index)) for index in newest_first],
      "an administrator sees every package with its version and active installation counts", len(shown))
check(len({tuple(row[3]) for row in shown}) == 1 and "administer" in shown[0][3], "an administrator may do everything everywhere",
      shown[0][3])
ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="package-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check([row[:3] for row in shown] == [(f"pkg_{index:05d}", version_count(index), active_count(index))
                                     for index in newest_first if project(index) == "alpha"],
      "a one-project caller sees only that project's packages, with the same counts", len(shown))
check(all(row[3] == ["view", "edit"] for row in shown), "the caller's permissions in that project are shown on each",
      shown[0][3] if shown else None)

print(f"Package list bounds verified: {passed} checks passed.")
