import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'dataset_changes_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.datasets_ext import DatasetTransaction  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
TRANSACTIONS = 2_000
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
client.post("/tenancy/organizations", json={"id": "dataset-org", "display_name": "Dataset Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "dataset-org", "display_name": project_id})

"""A dataset's change feed reads only the records after `since_seq`, not the branch's whole history.

The master branch holds TRANSACTIONS transactions of every kind with a few records each; another
branch and another dataset hold transactions that never appear.
"""

NOW = 1_700_000_000
KINDS = ("SNAPSHOT", "APPEND", "UPDATE", "DELETE")
with engine.begin() as conn:
    conn.execute(models.DataAsset.__table__.insert(), [
        {"id": dataset_id, "project_id": "alpha", "display_name": dataset_id, "kind": "dataset", "asset_schema": {},
         "records": [], "created_at": NOW, "updated_at": NOW} for dataset_id in ("events", "other")])
    rows = []
    for seq in range(TRANSACTIONS):
        rows.append({"id": f"txn_{seq:05d}", "dataset_id": "events", "branch": "master", "txn_type": KINDS[seq % 4],
                     "primary_key": "id", "records": [{"id": f"r{seq}_{k}", "seq": seq} for k in range(3)],
                     "row_count": 3, "status": "COMMITTED", "seq": seq, "created_at": NOW + seq})
    for seq in range(50):
        rows.append({"id": f"dev_{seq:05d}", "dataset_id": "events", "branch": "dev", "txn_type": "APPEND",
                     "primary_key": "id", "records": [{"id": f"dev{seq}"}], "row_count": 1, "status": "COMMITTED",
                     "seq": TRANSACTIONS + seq, "created_at": NOW})
        rows.append({"id": f"oth_{seq:05d}", "dataset_id": "other", "branch": "master", "txn_type": "APPEND",
                     "primary_key": "id", "records": [{"id": f"oth{seq}"}], "row_count": 1, "status": "COMMITTED",
                     "seq": TRANSACTIONS + seq, "created_at": NOW})
    conn.execute(DatasetTransaction.__table__.insert(), rows)


def expected(since):
    return [{"id": f"r{seq}_{k}", "seq": seq} for seq in range(since + 1, TRANSACTIONS) if KINDS[seq % 4] != "DELETE"
            for k in range(3)]


def changes(label, since, branch="master", dataset="events"):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get(f"/datasets/{dataset}/changes", params={"since_seq": since, "branch": branch})
    check(response.status_code == 200, f"{label} responds", response.text)
    body = response.json()
    print(f"{label}: {body['change_count']} changes, {statements.count} statements, identity-map peak {watch.peak}")
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)
    return body


for since in (-1, 0, 1_000, TRANSACTIONS - 10, TRANSACTIONS - 1, TRANSACTIONS + 500):
    body = changes(f"since {since}", since)
    check(body["changes"] == expected(since), f"since {since}: changes in seq order, DELETE left out", body["change_count"])
    check(body["change_count"] == len(expected(since)), f"since {since}: change count", body["change_count"])
    check(body["latest_seq"] == max(since, TRANSACTIONS - 1), f"since {since}: latest seq", body["latest_seq"])

body = changes("dev branch", TRANSACTIONS + 40, branch="dev")
check(body["changes"] == [{"id": f"dev{seq}"} for seq in range(41, 50)] and body["latest_seq"] == TRANSACTIONS + 49,
      "another branch's feed is its own", body)
body = changes("empty branch", -1, branch="nothing")
check(body["changes"] == [] and body["latest_seq"] == -1, "a branch with no transactions has no changes", body)

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="dataset-org", project_ids=["beta"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    response = client.get("/datasets/events/changes", params={"since_seq": -1})
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check(response.status_code in (403, 404), "a caller without the dataset's project is refused", response.status_code)

print(f"Dataset changes bounds verified: {passed} checks passed.")
