"""A caller's projects and permissions are worked out in a few queries, not two per project.

Every list that names the caller's projects asks `tenancy.accessible_project_ids`, which
worked out the caller's permissions in each project they hold a membership in by reading the
project and the membership again, one project at a time. It now reads the projects'
organizations in batches of 500 and reuses the memberships it has just read, and
`GET /tenancy/projects` does the same for the projects it lists. Measured as the number of
statements and the high-water mark of the session's identity map, and checked against
`tenancy.project_permissions`, which still decides one project at a time.

Run from the repository root:  python oms/test_project_permission_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'project_permission_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import production_auth  # noqa: E402
from app import tenancy  # noqa: E402
from app.tenancy import PlatformOrganization, PlatformProject, ProjectMembership  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
CEILING = 2 * CORPUS + 100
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


ROLES = ("viewer", "editor", "operator", "approver", "administrator")


def organization(index):
    # Every tenth project is another organization's: a membership there grants nothing.
    return "other-org" if index % 10 == 0 else "home-org"


def has_membership(index):
    return index % 7 != 3


with SessionLocal() as db:
    db.execute(PlatformOrganization.__table__.insert(), [
        {"id": org, "display_name": org, "status": "ACTIVE", "created_at": 1, "updated_at": 1} for org in ("home-org", "other-org")])
    db.execute(PlatformProject.__table__.insert(), [{
        "id": f"proj_{index:04d}", "organization_id": organization(index), "display_name": f"Project {index:04d}",
        "status": "ACTIVE", "created_at": 1, "updated_at": 1,
    } for index in range(CORPUS)])
    memberships = [{
        "id": f"m_{index:04d}", "project_id": f"proj_{index:04d}", "principal_id": "member", "role": ROLES[index % len(ROLES)],
        "permissions": ["export"] if index % 4 == 0 else [], "created_at": 1, "updated_at": 1,
    } for index in range(CORPUS) if has_membership(index)]
    # A membership in a project that no longer exists, and another person's membership.
    memberships += [{"id": "m_gone", "project_id": "proj_gone", "principal_id": "member", "role": "viewer", "permissions": [],
                     "created_at": 1, "updated_at": 1},
                    {"id": "m_else", "project_id": "proj_0003", "principal_id": "someone-else", "role": "administrator",
                     "permissions": [], "created_at": 1, "updated_at": 1}]
    db.execute(ProjectMembership.__table__.insert(), memberships)
    db.commit()

MEMBER = production_auth.Principal("member", "Member", None, ["operator"], ["view", "edit", "execute"],
                                   organization_id="home-org", project_ids=["proj_0003"])


def one_at_a_time(project_ids):
    with SessionLocal() as db:
        return {project_id: tenancy.project_permissions(db, MEMBER, project_id) for project_id in project_ids}


with SessionLocal() as db, IdentityMapWatch() as watch, StatementCount() as statements:
    granted = tenancy.project_permission_map(db, MEMBER)
check(statements.count <= 6, "the caller's permission map takes a few statements, not two per project", statements.count)
check(watch.peak <= CEILING, f"the map held at most {CEILING} rows", watch.peak)
candidates = sorted({f"proj_{index:04d}" for index in range(CORPUS) if has_membership(index)} | {"proj_gone", "proj_0003"})
check(sorted(granted) == candidates, "every project the caller holds a membership in, or is named in, is mapped", len(granted))
check({key: set(value) for key, value in granted.items()} == one_at_a_time(candidates),
      "each project's permissions are what project_permissions decides for it alone")
check(granted["proj_0020"] == frozenset() and "view" in granted["proj_0001"], "another organization's project grants nothing")
check(set(granted["proj_0003"]) == {"view", "edit", "execute"}, "a project named on the principal grants its permissions",
      granted["proj_0003"])

app.dependency_overrides[production_auth.current_principal] = lambda: MEMBER
try:
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/tenancy/projects")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(response.status_code == 200, "the project list answers", response.text[:300])
check(statements.count <= STATEMENT_CEILING, f"the project list takes at most {STATEMENT_CEILING} statements", statements.count)
check(watch.peak <= CEILING, f"the project list held at most {CEILING} rows", watch.peak)
listed = {item["id"]: item["permissions"] for item in response.json()}
expected = {project_id: sorted(allowed) for project_id, allowed in one_at_a_time(candidates).items()
            if "view" in allowed and project_id != "proj_gone"}
check(listed == expected, "the list shows each existing project the caller may view, with its permissions there", (len(listed), len(expected)))

print(f"Project permission bounds verified: {passed} checks passed.")
