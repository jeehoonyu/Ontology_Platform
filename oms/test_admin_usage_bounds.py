"""Usage summaries and quota checks add up usage in SQL.

`GET /admin/usage/summary` loaded every usage record in scope as a full row to add them up
by project, principal, organization, resource or metric, and `POST /admin/usage/check-quota`
loaded every record of the scope and metric to add up one number. Usage records only grow.
Both now sum in SQL. Measured as the high-water mark of the session's identity map, and
checked against the totals worked out here.

Run from the repository root:  python oms/test_admin_usage_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'admin_usage_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 3_000
CEILING = 10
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


from app.admin_usage import UsageRecord  # noqa: E402

PROJECTS = ["default", "default", "analytics"]
ORGANIZATIONS = ["acme", None, "", "globex"]
METRICS = ["compute_seconds", "rows", "storage_bytes"]
records = [
    {"id": f"usage_{index:05d}", "principal": f"user_{index % 5}", "project": PROJECTS[index % len(PROJECTS)],
     "organization": ORGANIZATIONS[index % len(ORGANIZATIONS)], "resource_type": f"type_{index % 4}",
     "resource_id": None if index % 6 == 0 else f"resource_{index % 9}", "metric": METRICS[index % len(METRICS)],
     # Quarters add up exactly, so the totals compare exactly.
     "value": (index % 17) * 0.25, "created_at": index}
    for index in range(CORPUS)
]
with SessionLocal() as db:
    db.execute(UsageRecord.__table__.insert(), records)
    db.commit()


def key_of(row, group_by):
    return str({"project": row["project"], "principal": row["principal"], "organization": row["organization"] or "(none)",
                "resource": row["resource_id"] or row["resource_type"], "metric": row["metric"]}.get(group_by, row["project"]))


cases = [({}, "project"), ({"group_by": "principal"}, "principal"), ({"group_by": "organization"}, "organization"),
         ({"group_by": "resource", "metric": "rows"}, "resource"), ({"group_by": "metric", "project": "default"}, "metric"),
         ({"group_by": "nonsense"}, "nonsense")]
for params, group_by in cases:
    chosen = [row for row in records
              if (not params.get("project") or row["project"] == params["project"])
              and (not params.get("metric") or row["metric"] == params["metric"])]
    totals = {}
    for row in chosen:
        totals[key_of(row, group_by)] = totals.get(key_of(row, group_by), 0.0) + row["value"]
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/admin/usage/summary", params=params)
    check(response.status_code == 200, f"the summary by {group_by} answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"by {group_by}: held at most {CEILING} rows, not every record", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"by {group_by}: at most {STATEMENT_CEILING} statements", statements.count)
    check(body["record_count"] == len(chosen), f"by {group_by}: every record in scope counted", body["record_count"])
    check(body["total"] == round(sum(totals.values()), 6), f"by {group_by}: the total adds up", body["total"])
    check({row["key"]: row["value"] for row in body["breakdown"]} == {key: round(value, 6) for key, value in totals.items()},
          f"by {group_by}: each group's total as the old sum", body["breakdown"][:5])
    values = [row["value"] for row in body["breakdown"]]
    check(values == sorted(values, reverse=True), f"by {group_by}: largest first", values)

response = client.post("/admin/usage/quotas", json={"scope_type": "project", "scope_id": "default", "metric": "rows", "limit_value": 100.0})
check(response.status_code == 201, "a quota is set", response.text[:300])
for scope_type, scope_id, metric in (("project", "default", "rows"), ("organization", "acme", "compute_seconds"), ("project", "nobody", "rows")):
    expected = round(sum(row["value"] for row in records if row["metric"] == metric
                         and (row["project"] if scope_type == "project" else row["organization"]) == scope_id), 6)
    with IdentityMapWatch() as watch:
        response = client.post("/admin/usage/check-quota", json={"scope_type": scope_type, "scope_id": scope_id, "metric": metric})
    if scope_id == "nobody" and response.status_code == 403:
        continue
    check(response.status_code == 200, f"the {scope_type} quota check answers", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"the {scope_type} quota check held at most {CEILING} rows", watch.peak)
    check(body["usage"] == expected, f"{scope_type} {scope_id} usage as the old sum", (body["usage"], expected))
    if scope_id == "default":
        check(body["limit"] == 100.0 and body["within_limit"] == (expected <= 100.0), "the quota is judged on that usage", body)

print(f"Admin usage bounds verified: {passed} checks passed.")
