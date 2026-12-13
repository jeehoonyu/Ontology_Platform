"""A stream's metrics count its records in SQL.

`GET /streams/{id}/metrics` loaded every record of the stream as a full row, payload
included, to count them and read the first and last timestamps, and a stream's records are
the platform's largest table. It now counts and takes the earliest and latest timestamp in
SQL. Measured as the high-water mark of the session's identity map, and checked against the
values worked out here.

Run from the repository root:  python oms/test_stream_metrics_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stream_metrics_bounds.db')}"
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


from app.streaming import Stream, StreamRecord  # noqa: E402

with SessionLocal() as db:
    for stream_id in ("sensors", "single", "flat", "empty"):
        db.add(Stream(id=stream_id, project_id="default", display_name=stream_id, schema_={}, retention_seconds=86400,
                      archive_policy={}, next_sequence=0, created_at=1))
    db.commit()
    records = [
        {"id": f"record_{index:05d}", "stream_id": "sensors" if index % 4 else "flat", "sequence": index,
         "payload": {"padding": "x" * 60},
         # Out of order, so the first and last inserted are not the earliest and latest.
         "ts": 1_000 if index % 4 == 0 else 50_000 + (index * 7919) % CORPUS,
         "archived": False, "archived_at": None, "created_at": 1}
        for index in range(CORPUS)
    ] + [{"id": "record_single", "stream_id": "single", "sequence": 0, "payload": {}, "ts": 77,
          "archived": False, "archived_at": None, "created_at": 1}]
    db.execute(StreamRecord.__table__.insert(), records)
    db.commit()


def expected(stream_id):
    mine = [row["ts"] for row in records if row["stream_id"] == stream_id]
    if not mine:
        return 0, None, None, 0.0
    span = max(mine) - min(mine)
    return len(mine), min(mine), max(mine), round(len(mine) / span, 6) if span > 0 else float(len(mine))


for stream_id in ("sensors", "flat", "single", "empty"):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get(f"/streams/{stream_id}/metrics")
    check(response.status_code == 200, f"{stream_id}: the metrics answer", response.text[:300])
    body = response.json()
    check(watch.peak <= CEILING, f"{stream_id}: held at most {CEILING} rows, not every record", watch.peak)
    check(statements.count <= STATEMENT_CEILING, f"{stream_id}: at most {STATEMENT_CEILING} statements", statements.count)
    check((body["record_count"], body["first_ts"], body["last_ts"], body["records_per_second"]) == expected(stream_id),
          f"{stream_id}: count, first and last timestamp and rate as before", (body, expected(stream_id)))

print(f"Stream metrics bounds verified: {passed} checks passed.")
