"""The runtime summary reads each SLO policy's newest evaluation in batches.

`GET /runtime/observability/summary` lists the newest evaluation of every enabled SLO policy
of the project. It read them one query per policy. It now reads them in batches of 500
policies, a grouped newest time joined back to its rows; of two evaluations made in the same
second the one with the larger id wins, where before the database picked either. Measured as
the number of statements, and checked against the newest evaluations worked out here.

Run from the repository root:  python oms/test_runtime_slo_summary_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'runtime_slo_summary_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402,F401
from app.runtime_observability import RuntimeSloEvaluation, RuntimeSloPolicy  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 3_100
STATEMENT_CEILING = 20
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




POLICIES = 1_000
policies, evaluations, expected = [], [], {}
for i in range(POLICIES + 50):
    enabled = i < POLICIES
    pid = f"policy_{i:05d}"
    policies.append({"id": pid, "project_id": "default", "display_name": f"SLO {i}", "job_type": None,
                     "metric": "availability", "operator": ">=", "threshold": 0.9, "window_seconds": 86400,
                     "severity": "critical" if i % 2 else "warning", "enabled": enabled,
                     "created_at": 1, "updated_at": 1})
    if i % 10 == 9:
        continue  # never evaluated
    times = [100, 300 + i, 200]
    for n, at in enumerate(times):
        status = "FAIL" if (i + n) % 3 == 0 else "PASS"
        evaluations.append({"id": f"eval_{i:05d}_{n}", "project_id": "default", "policy_id": pid, "status": status,
                            "observed_value": i + n / 10, "threshold": 0.9, "sample_count": n, "details": {"n": n},
                            "created_at": at})
    newest = evaluations[-2]
    if i % 7 == 0:
        # Made in the same second as the newest: the larger id wins.
        tie = {**newest, "id": f"eval_{i:05d}_z", "status": "FAIL", "observed_value": -1.0}
        evaluations.append(tie)
        newest = tie
    if enabled:
        expected[pid] = newest
with SessionLocal() as db:
    db.execute(RuntimeSloPolicy.__table__.insert(), policies)
    db.execute(RuntimeSloEvaluation.__table__.insert(), evaluations)
    db.commit()

with StatementCount() as statements, IdentityMapWatch() as watch:
    response = client.get("/runtime/observability/summary", params={"project_id": "default"})
check(response.status_code == 200, "summary", response.text[:300])
summary = response.json()
check(statements.count <= STATEMENT_CEILING, "statements for the summary", statements.count)
check(watch.peak <= CEILING, "identity map peak for the summary", watch.peak)
rows = summary["slo_evaluations"]
check([r["policy_id"] for r in rows] == list(expected), "one row per evaluated enabled policy, in policy order",
      len(rows))
by_policy = {p["id"]: p for p in policies}
for row in rows:
    want = expected[row["policy_id"]]
    policy = by_policy[row["policy_id"]]
    for field in ("id", "status", "observed_value", "sample_count", "details", "created_at"):
        check(row[field] == want[field], f"{row['policy_id']} {field}", (row[field], want[field]))
    check((row["display_name"], row["metric"], row["severity"]) == (policy["display_name"], policy["metric"], policy["severity"]),
          f"{row['policy_id']} policy fields")
check(summary["warnings"] == [f"{r['display_name']} is breaching" for r in rows if r["status"] == "FAIL"], "warnings")
check(any(r["id"].endswith("_z") for r in rows), "ties were exercised")

print(f"RUNTIME SLO SUMMARY BOUNDS verified: {passed} checks, {statements.count} statements for {POLICIES} policies.")
