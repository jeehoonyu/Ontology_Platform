"""Listing artifacts reads each one's revision, lease, job and collaboration in batches.

`GET /artifacts` describes every artifact with its current revision, its lease, its newest
job in its own project, its collaboration counts and the caller's permissions. It read those
with eight queries per artifact. It now reads each of them for 500 artifacts at a time and
each project's permissions once. Measured as the number of statements and the high-water
mark of the session's identity map, and checked against `GET /artifacts/{id}`, which still
describes one artifact the old way, for an administrator and for a caller who sees one
project.

Run from the repository root:  python oms/test_artifact_list_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'artifact_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
import time  # noqa: E402
from app import production_auth  # noqa: E402
from app.platform_runtime import (  # noqa: E402
    ArtifactChangeProposal, ArtifactCollaborationEvent, ArtifactCollaborationParticipant, ArtifactLease,
    ArtifactReviewComment, ArtifactRevision, PlatformArtifact, PlatformJob,
)
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 600
CEILING = 4 * CORPUS
STATEMENT_CEILING = 30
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
client.post("/tenancy/organizations", json={"id": "artifact-org", "display_name": "Artifact Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "artifact-org", "display_name": project_id})

NOW = int(time.time())


def project(index):
    return ok_projects[index % 2]


with SessionLocal() as db:
    db.execute(PlatformArtifact.__table__.insert(), [{
        "id": f"art_{index:04d}", "project_id": project(index), "artifact_type": "workshop", "display_name": f"Artifact {index}",
        "status": "DRAFT", "current_revision": 1 + index % 2, "published_revision": 1, "lock_version": index,
        "owner": "seed", "metadata": {}, "created_at": index, "updated_at": index,
    } for index in range(CORPUS)])
    db.execute(ArtifactRevision.__table__.insert(), [{
        "id": f"rev_{index:04d}_{n}", "artifact_id": f"art_{index:04d}", "revision": n,
        "state": {"revision": n, "padding": "x" * 40}, "layout": {"n": n}, "validation": {"targets": [f"t{n}"]},
        "author": "seed", "created_at": n,
    } for index in range(CORPUS) for n in (1, 2)])
    # A live lease on every fifth artifact and an expired one, which is not shown, on the next.
    db.execute(ArtifactLease.__table__.insert(), [{
        "id": f"lease_{index:04d}", "artifact_id": f"art_{index:04d}", "holder": f"holder{index}", "token": f"tok{index}",
        "created_at": 1, "updated_at": 1, "expires_at": NOW + 3_600 if index % 5 == 0 else NOW - 10,
    } for index in range(CORPUS) if index % 5 in (0, 1)])
    # Jobs on every third artifact; the newest of all names it from the other project, and is not its job.
    db.execute(PlatformJob.__table__.insert(), [{
        "id": f"job_{index:04d}_{n}", "project_id": project(index) if n < 3 else project(index + 1), "job_type": "validate",
        "status": "SUCCEEDED", "actor": "seed", "subject_type": "artifact", "subject_id": f"art_{index:04d}",
        "payload": {}, "result": {"n": n}, "created_at": n, "updated_at": 10 * n,
    } for index in range(CORPUS) if index % 3 == 0 for n in range(4)])
    db.execute(ArtifactCollaborationParticipant.__table__.insert(), [{
        "id": f"part_{index:04d}_{n}", "artifact_id": f"art_{index:04d}", "principal_id": f"p{n}", "display_name": f"P{n}",
        "client_id": f"c{index}{n}", "token": f"pt{index}_{n}", "color": "#000", "cursor": {}, "selection": [],
        "joined_at": 1, "heartbeat_at": 1, "expires_at": NOW + 3_600 if n else NOW - 10,
    } for index in range(CORPUS) for n in range(index % 4)])
    db.execute(ArtifactCollaborationEvent.__table__.insert(), [{
        "artifact_id": f"art_{index:04d}", "actor": "seed", "event_type": "edit", "lock_version": 1, "revision": 1,
        "payload": {}, "created_at": n,
    } for index in range(CORPUS) if index % 2 == 0 for n in range(2)])
    db.execute(ArtifactReviewComment.__table__.insert(), [{
        "id": f"comment_{index:04d}_{n}", "artifact_id": f"art_{index:04d}", "project_id": project(index), "revision": 1,
        "target": "root", "thread_id": f"th{index}", "body": "b", "status": "OPEN" if n else "RESOLVED", "author": "seed",
        "created_at": n, "updated_at": n,
    } for index in range(CORPUS) for n in range(index % 3)])
    db.execute(ArtifactChangeProposal.__table__.insert(), [{
        "id": f"prop_{index:04d}_{n}", "artifact_id": f"art_{index:04d}", "project_id": project(index), "base_revision": 1,
        "base_lock_version": 1, "title": "t", "commands": [], "targets": [], "validation": {},
        "status": ("OPEN", "APPROVED", "CONFLICT", "REJECTED")[n], "author": "seed", "created_at": n, "updated_at": n,
    } for index in range(CORPUS) for n in range(index % 5)])
    db.commit()


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/artifacts")
    check(response.status_code == 200, f"{label}: the list answers", response.text[:300])
    check(watch.peak <= CEILING, f"{label}: held at most {CEILING} rows", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{label}: at most {STATEMENT_CEILING} statements, not eight per artifact",
          statements.count)
    return response.json()


def same_as_detail(shown, label):
    # Every seventh artifact is read again one at a time; its description must be the same.
    for item in shown[::7]:
        detail = client.get(f"/artifacts/{item['id']}")
        check(detail.status_code == 200 and detail.json() == item, f"{label}: {item['id']} is described as on its own page",
              (item, detail.json()))


newest_first = [f"art_{index:04d}" for index in reversed(range(CORPUS))]
shown = listing("administrator")
check([item["id"] for item in shown] == newest_first, "an administrator sees every artifact, newest first", len(shown))
by_id = {item["id"]: item for item in shown}
check(by_id["art_0001"]["state"]["revision"] == 2 and by_id["art_0002"]["state"]["revision"] == 1,
      "each artifact shows its current revision")
check(by_id["art_0005"]["lease"] == {"holder": "holder5", "expires_at": NOW + 3_600} and by_id["art_0006"]["lease"] is None,
      "a live lease is shown and an expired one is not")
check(by_id["art_0003"]["execution"]["id"] == "job_0003_2", "the newest job is the newest in the artifact's own project",
      by_id["art_0003"]["execution"])
check(by_id["art_0004"]["execution"] is None, "an artifact with no job shows none")
check(by_id["art_0003"]["collaboration"]["active_participants"] == 2 and by_id["art_0004"]["collaboration"]["active_participants"] == 0,
      "only unexpired participants are counted", by_id["art_0003"]["collaboration"])
check(by_id["art_0004"]["collaboration"]["open_proposals"] == 3 and by_id["art_0005"]["collaboration"]["open_comments"] == 1,
      "open comments and open proposals are counted", (by_id["art_0004"]["collaboration"], by_id["art_0005"]["collaboration"]))
check(by_id["art_0002"]["collaboration"]["event_cursor"] > 0 and by_id["art_0001"]["collaboration"]["event_cursor"] == 0,
      "the event cursor is the latest event, or 0")
same_as_detail(shown, "administrator")

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="artifact-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    shown = listing("alpha operator")
    check([item["id"] for item in shown] == [row for row in newest_first if project(int(row[-4:])) == "alpha"],
          "a one-project caller sees only that project's artifacts", len(shown))
    check(all(item["permissions"] == ["view", "edit", "execute"] for item in shown), "with that caller's permissions there",
          shown[0]["permissions"])
    same_as_detail(shown, "alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"Artifact list bounds verified: {passed} checks passed.")
