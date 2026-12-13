import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stream_summary_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app import streaming  # noqa: E402
from app.stream_processing import StreamProcessingReceipt, StreamProcessor  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
PROCESSORS = 600
STREAMS = 20
RECORDS = 30
CEILING = 700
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
client.post("/tenancy/organizations", json={"id": "stream-org", "display_name": "Stream Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "stream-org", "display_name": project_id})

"""The stream processing summary counts every processor's backlog in one grouped query.

PROCESSORS processors read STREAMS streams; some also join a second stream, and a few name the
same stream twice. Each has receipts for part of its stream, and a receipt by another processor
does not count. One enabled processor sits exactly at its backlog limit; one disabled processor
over its limit does not turn backpressure on.
"""

NOW = 1_700_000_000
client.get("/api/v1/streams/processing/summary", params={"project_id": "alpha"})
streams = [{"id": f"s{n:02d}", "project_id": "alpha", "display_name": f"s{n}", "created_at": NOW} for n in range(STREAMS)]
records = [{"id": f"s{n:02d}_r{k:02d}", "stream_id": f"s{n:02d}", "sequence": k, "payload": {}, "ts": NOW, "created_at": NOW}
           for n in range(STREAMS) for k in range(RECORDS)]
processors, receipts, expected = [], [], {}
for index in range(PROCESSORS):
    stream = index % STREAMS
    join = None
    if index % 3 == 0:
        join = (stream + 1) % STREAMS
    elif index % 7 == 0:
        join = stream  # the same stream twice counts its records once
    handled = index % RECORDS
    for k in range(handled):
        receipts.append({"id": f"rc_{index}_{k}", "processor_id": f"proc_{index:04d}", "project_id": "alpha",
                         "record_id": f"s{stream:02d}_r{k:02d}", "partition_key": "p", "status": "PROCESSED",
                         "run_id": "run", "created_at": NOW})
    backlog = (RECORDS - handled) + (RECORDS if join is not None and join != stream else 0)
    expected[f"proc_{index:04d}"] = backlog
    processors.append({"id": f"proc_{index:04d}", "project_id": "alpha", "stream_id": f"s{stream:02d}",
                       "join_stream_id": f"s{join:02d}" if join is not None else None, "display_name": f"p{index}",
                       "allowed_lateness_seconds": 0, "late_policy": "quarantine", "aggregation": "count",
                       "join_type": "inner", "max_batch_records": 1000, "max_backlog_records": 10_000,
                       "backpressure_mode": "reject", "enabled": True, "created_by": "test",
                       "created_at": NOW, "updated_at": NOW})
# A receipt by one processor never clears another's backlog.
receipts.append({"id": "rc_foreign", "processor_id": "proc_9999", "project_id": "alpha", "record_id": "s00_r29",
                 "partition_key": "p", "status": "PROCESSED", "run_id": "run", "created_at": NOW})
processors[5].update(enabled=False, max_backlog_records=1)
# A beta processor on an alpha stream is not part of alpha's summary.
processors.append({**processors[1], "id": "proc_beta", "project_id": "beta", "max_backlog_records": 1})

with engine.begin() as conn:
    conn.execute(streaming.Stream.__table__.insert(), streams)
    conn.execute(streaming.StreamRecord.__table__.insert(), records)
    conn.execute(StreamProcessor.__table__.insert(), processors)
    conn.execute(StreamProcessingReceipt.__table__.insert(), receipts)


def summary(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/api/v1/streams/processing/summary", params={"project_id": "alpha"})
    check(response.status_code == 200, f"{label} responds", response.text)
    body = response.json()
    print(f"{label}: backlog {body['backlog']}, {statements.count} statements, identity-map peak {watch.peak}")
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)
    return body


body = summary("no processor at its limit")
check(body["processors"] == PROCESSORS and body["enabled_processors"] == PROCESSORS - 1, "processor counts", body)
check(body["backlog"] == sum(expected.values()), "backlog sums every alpha processor's own backlog", body["backlog"])
check(body["backpressure_active"] is False, "a disabled processor over its limit does not count", body)

with engine.begin() as conn:
    conn.execute(StreamProcessor.__table__.update().where(StreamProcessor.id == "proc_0011")
                 .values(max_backlog_records=expected["proc_0011"]))
body = summary("one processor at its limit")
check(body["backpressure_active"] is True, "an enabled processor at its limit turns backpressure on", body)
with engine.begin() as conn:
    conn.execute(StreamProcessor.__table__.update().where(StreamProcessor.id == "proc_0011")
                 .values(max_backlog_records=expected["proc_0011"] + 1))
body = summary("one processor just under its limit")
check(body["backpressure_active"] is False, "one record under the limit leaves backpressure off", body)

# The platform's event-consistency check counts the same backlogs across every project, once each.
with StatementCount() as statements:
    response = client.get("/system/event-consistency")
check(response.status_code == 200, "event consistency responds", response.text)
counts = next(value for value in response.json().values() if isinstance(value, dict) and "stream_processing_backlog" in value)
print(f"event consistency: backlog {counts['stream_processing_backlog']}, {statements.count} statements")
beta_backlog = RECORDS  # the beta copy of proc_0001 has no receipts of its own
check(counts["stream_processing_backlog"] == sum(expected.values()) + beta_backlog,
      "event consistency sums every processor's backlog", counts)
over = 2  # proc_0005 (disabled, limit 1) and proc_beta (limit 1); proc_0011 sits one under its limit
check(counts["stream_processors_over_capacity"] == over, "processors at or over their limit, enabled or not", counts)
check(statements.count <= 200, "event consistency stays under 200 statements", statements.count)

print(f"Stream summary bounds verified: {passed} checks passed.")
