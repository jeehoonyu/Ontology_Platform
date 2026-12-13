import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'data_contract_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.reliability_ops import DataQualityContract, DataQualityRun  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CONTRACTS = 1_200
RUNS_EACH = 5
CEILING = 2_600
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
client.post("/tenancy/organizations", json={"id": "contract-org", "display_name": "Contract Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "contract-org", "display_name": project_id})

"""The data contract list reads only each contract's newest run, in batches, not every run.

CONTRACTS contracts in alpha, beta or no project each have up to RUNS_EACH runs. Some contracts
have no runs, some have two runs at the newest time (the larger run id is shown), and some have a
newer run filed under another project, which does not count, as the contract's runs list reads it.
"""

NOW = 1_700_000_000
client.get("/reliability/data-contracts")  # creates the reliability tables
contracts, runs, expected_latest = [], [], {}


def project_of(index):
    return ("alpha", "beta", None)[index % 3]


for index in range(CONTRACTS):
    contract_id = f"contract_{index:05d}"
    project = project_of(index)
    contracts.append({"id": contract_id, "project_id": project, "display_name": contract_id, "asset_id": "asset",
                      "checks": [], "thresholds": {}, "enabled": True, "created_at": NOW, "updated_at": NOW + index})
    kind = index % 7
    if kind == 0:
        continue  # no runs
    newest = None
    for run in range(RUNS_EACH):
        row = {"id": f"run_{index:05d}_{run}", "project_id": project, "contract_id": contract_id, "asset_id": "asset",
               "status": "PASS", "row_count": run, "check_results": [], "summary": {}, "created_at": NOW + run}
        runs.append(row)
        newest = row
    if kind == 1:  # a second run at the newest time with a smaller id: the larger id stays shown
        runs.append({**newest, "id": f"run_{index:05d}_0tie"})
    if kind == 2:  # a newer run filed under another project does not count
        runs.append({**newest, "id": f"run_{index:05d}_stray", "project_id": "zeta" if project else "alpha",
                     "created_at": NOW + 99})
    if kind == 3:  # a run at the newest time under another project does not count either
        runs.append({**newest, "id": f"run_{index:05d}_zstray", "project_id": "zeta" if project else "alpha"})
    expected_latest[contract_id] = newest["id"]

with engine.begin() as conn:
    conn.execute(DataQualityContract.__table__.insert(), contracts)
    conn.execute(DataQualityRun.__table__.insert(), runs)

newest_first = [f"contract_{index:05d}" for index in reversed(range(CONTRACTS))]


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/reliability/data-contracts")
    check(response.status_code == 200, f"{label} list responds", response.text)
    body = response.json()
    print(f"{label}: {len(body)} contracts, {statements.count} statements, identity-map peak {watch.peak}")
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)
    return body


def check_latest(body, label):
    for contract in body:
        latest = contract["latest_run"]
        want = expected_latest.get(contract["id"])
        check((latest or {}).get("id") == want, f"{label} newest run of {contract['id']}", latest)
        if latest:
            check(latest["project_id"] == contract["project_id"], f"{label} run in the contract's project", latest)


body = listing("admin")
check([contract["id"] for contract in body] == newest_first, "admin sees every contract, newest first", len(body))
check_latest(body, "admin")
for contract in body[::97]:
    runs_list = client.get(f"/reliability/data-contracts/{contract['id']}/runs").json()
    check((contract["latest_run"] or {}).get("created_at") == (runs_list[0]["created_at"] if runs_list else None),
          f"the listed newest run matches the runs list for {contract['id']}", runs_list[:2])

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="contract-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    body = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check([contract["id"] for contract in body] == [c for c in newest_first if project_of(int(c[-5:])) == "alpha"],
      "a one-project caller sees only that project's contracts", len(body))
check_latest(body, "alpha operator")

print(f"Data contract list bounds verified: {passed} checks passed.")
