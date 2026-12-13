import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'lineage_staleness_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.lineage_ops import LinBuildRecord  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
UPSTREAM = 1_500
CEILING = 50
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
client.post("/tenancy/organizations", json={"id": "lineage-org", "display_name": "Lineage Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "lineage-org", "display_name": project_id})

"""Staleness reads every upstream dataset's latest build in batches, not one query per dataset.

The target dataset is fed by UPSTREAM pipelines, each reading its own upstream dataset. Upstream
dataset i has builds that exercise the pick rule: a failed build that is newest, a build with no
completed_at that falls back to started_at, and ties that keep the first row read.
"""

NOW = 1_700_000_000
assets, pipelines, builds = [], [], []


def asset(asset_id, project_id="alpha"):
    assets.append({"id": asset_id, "project_id": project_id, "display_name": asset_id, "kind": "dataset",
                   "asset_schema": {}, "records": [], "created_at": NOW, "updated_at": NOW})


def build(build_id, dataset_id, completed_at, started_at=None, status="SUCCEEDED"):
    builds.append({"id": build_id, "dataset_id": dataset_id, "status": status, "records_in": 0, "records_out": 0,
                   "started_at": started_at, "completed_at": completed_at})


asset("target")
build("target-b", "target", NOW + 1000)
expected = []
for i in range(UPSTREAM):
    uid = f"up_{i:05d}"
    asset(uid)
    pipelines.append({"id": f"pipe_{i:05d}", "project_id": "alpha", "display_name": uid, "input_asset_id": uid,
                      "output_asset_id": "target", "mode": "batch", "steps": [], "created_at": NOW, "updated_at": NOW})
    kind = i % 5
    if kind == 0:
        continue  # no builds at all: skipped
    if kind == 1:
        build(f"{uid}-old", uid, NOW + 500)
        build(f"{uid}-failed", uid, NOW + 5000, status="FAILED")  # newer but failed: ignored
    elif kind == 2:
        build(f"{uid}-a", uid, NOW + 2000 + i)
        build(f"{uid}-b", uid, NOW + 1500)
        expected.append({"dataset_id": uid, "completed_at": NOW + 2000 + i, "build_id": f"{uid}-a"})
    elif kind == 3:
        build(f"{uid}-started", uid, None, started_at=NOW + 3000)  # falls back to started_at
        build(f"{uid}-blank", uid, None)  # neither time: sorts below the started-only build
        expected.append({"dataset_id": uid, "completed_at": NOW + 3000, "build_id": f"{uid}-started"})
    else:
        build(f"{uid}-first", uid, NOW + 4000, started_at=NOW)  # tie: first row read wins
        build(f"{uid}-second", uid, NOW + 4000, started_at=NOW)
        expected.append({"dataset_id": uid, "completed_at": NOW + 4000, "build_id": f"{uid}-first"})

# A beta dataset with a newer build feeds the target through a beta pipeline: hidden from alpha callers.
asset("beta_up", "beta")
pipelines.append({"id": "pipe_beta", "project_id": "beta", "display_name": "beta", "input_asset_id": "beta_up",
                  "output_asset_id": "target", "mode": "batch", "steps": [], "created_at": NOW, "updated_at": NOW})
build("beta_up-b", "beta_up", NOW + 9000)

with engine.begin() as conn:
    conn.execute(models.DataAsset.__table__.insert(), assets)
    conn.execute(models.PipelineDefinition.__table__.insert(), pipelines)
    conn.execute(LinBuildRecord.__table__.insert(), builds)


def staleness():
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/lineage/dataset/target/staleness")
    check(response.status_code == 200, "staleness responds", response.text)
    return response.json(), watch.peak, statements.count


ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="lineage-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    body, peak, statements = staleness()
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
print(f"alpha staleness: {statements} statements, identity-map peak {peak}")
check(body["is_stale"] is True and body["reason"] == "UPSTREAM_CHANGED", "target is stale", body)
check(body["this_completed_at"] == NOW + 1000, "target's own build", body)
check(body["newer_upstream"] == expected, "newer upstream builds match the pick rule, in graph order",
      body["newer_upstream"][:5])
check(all(row["dataset_id"] != "beta_up" for row in body["newer_upstream"]), "beta upstream stays hidden")
check(statements <= STATEMENT_CEILING, f"statements stay under {STATEMENT_CEILING}", statements)
check(peak <= CEILING, f"identity map stays under {CEILING}", peak)

body, peak, statements = staleness()
print(f"admin staleness: {statements} statements, identity-map peak {peak}")
check(body["newer_upstream"][-1] == {"dataset_id": "beta_up", "completed_at": NOW + 9000, "build_id": "beta_up-b"}
      or any(row["dataset_id"] == "beta_up" for row in body["newer_upstream"]), "admin sees the beta upstream", body)
check(len(body["newer_upstream"]) == len(expected) + 1, "admin sees every newer upstream", len(body["newer_upstream"]))
check(statements <= STATEMENT_CEILING, f"admin statements stay under {STATEMENT_CEILING}", statements)
check(peak <= CEILING, f"admin identity map stays under {CEILING}", peak)

print(f"Lineage staleness bounds verified: {passed} checks passed.")
