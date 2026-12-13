"""A stream replay checks which of its records already exist in batches.

A replay run writes one stream record per incoming record, with an id built from the run and
the record's position. To skip records that an earlier attempt of the same run already wrote,
it read each id with its own query before writing. It now reads the existing ids in batches of
500, so a replay of thousands of records costs a few dozen statements rather than one per
record. Measured as the number of statements, and checked against the ids and sequences
worked out here, including a run where part of the records were already written.

Run from the repository root:  python oms/test_stream_replay_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stream_replay_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import models, production_auth, streaming, tenancy  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
CORPUS = 2_000
STATEMENT_CEILING = 120
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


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


ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "operations", "organization_id": "acme", "display_name": "Operations"}), "create project", 201)
with SessionLocal() as db:
    db.add(tenancy.ProjectMembership(id="member_alice", project_id="operations", principal_id="alice", role="administrator", permissions=[], created_at=1, updated_at=1))
    db.commit()
principal = production_auth.Principal("alice", "Alice", "alice@example.test", ["administrator"], ["view", "edit", "execute", "administer"], organization_id="acme", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: principal

ok(client.post("/streams", json={"id": "sensor_stream", "project_id": "operations", "display_name": "Sensor Stream", "schema": {"asset_id": "string"}}), "create stream")


def stream_rows(run_id):
    with SessionLocal() as db:
        rows = db.query(streaming.StreamRecord).filter(streaming.StreamRecord.stream_id == "sensor_stream").all()
        return {row.id: (row.sequence, row.payload) for row in rows if row.id.startswith(f"streamrec_{run_id}_")}


# A whole replay of new records.
records = [{"asset_id": f"A-{index}", "reading": index} for index in range(CORPUS)]
job = ok(client.post("/ingestion/streams/sensor_stream/replay/enqueue", json={"records": records, "idempotency_key": "bulk-once"}), "enqueue bulk replay", 202)
run_id = job["run"]["id"]
with StatementCount() as counted:
    result = ok(client.post("/ingestion/workers/run-next", json={"job_id": job["job"]["id"]}), "run bulk replay")
check(result["job"]["status"] == "SUCCEEDED", "bulk replay succeeded", result["job"])
check(result["run"]["records_out"] == CORPUS, "bulk replay counts every record", result["run"])
check(counted.count <= STATEMENT_CEILING, "bulk replay statements stay bounded", counted.count)
rows = stream_rows(run_id)
check(set(rows) == {f"streamrec_{run_id}_{index}" for index in range(CORPUS)}, "every record id is written", len(rows))
check(sorted(sequence for sequence, _ in rows.values()) == list(range(1, CORPUS + 1)), "sequences run from 1 without gaps")
check(all(rows[f"streamrec_{run_id}_{index}"][1] == records[index] for index in range(CORPUS)), "each record keeps its payload")
check(rows[f"streamrec_{run_id}_0"][0] < rows[f"streamrec_{run_id}_{CORPUS - 1}"][0], "sequences follow record order")
bulk_count = counted.count

# A replay where an earlier attempt already wrote every third record: those are skipped,
# the rest are written, and only the rest take new sequences.
second = [{"asset_id": f"B-{index}", "reading": index} for index in range(CORPUS)]
job = ok(client.post("/ingestion/streams/sensor_stream/replay/enqueue", json={"records": second, "idempotency_key": "partial-once"}), "enqueue partial replay", 202)
run_id = job["run"]["id"]
already = [index for index in range(0, CORPUS, 3)]
with SessionLocal() as db:
    db.execute(streaming.StreamRecord.__table__.insert(), [
        {"id": f"streamrec_{run_id}_{index}", "stream_id": "sensor_stream", "sequence": 900_000 + index,
         "payload": {"earlier": index}, "ts": 1, "archived": False, "archived_at": None, "created_at": 1}
        for index in already
    ])
    db.commit()
with StatementCount() as counted:
    result = ok(client.post("/ingestion/workers/run-next", json={"job_id": job["job"]["id"]}), "run partial replay")
check(result["job"]["status"] == "SUCCEEDED", "partial replay succeeded", result["job"])
check(counted.count <= STATEMENT_CEILING, "partial replay statements stay bounded", counted.count)
rows = stream_rows(run_id)
check(len(rows) == CORPUS, "partial replay leaves one row per record", len(rows))
check(all(rows[f"streamrec_{run_id}_{index}"][1] == {"earlier": index} for index in already), "records written earlier are left as they were")
fresh = [index for index in range(CORPUS) if index % 3]
check(all(rows[f"streamrec_{run_id}_{index}"][1] == second[index] for index in fresh), "the rest are written with their payloads")
fresh_sequences = [rows[f"streamrec_{run_id}_{index}"][0] for index in fresh]
check(fresh_sequences == list(range(CORPUS + 1, CORPUS + 1 + len(fresh))), "only the new records take sequences, in order")
with SessionLocal() as db:
    check(db.get(streaming.Stream, "sensor_stream").next_sequence == CORPUS + len(fresh), "stream sequence counter moves by the records written",
          db.get(streaming.Stream, "sensor_stream").next_sequence)

# A small replay still works the same.
job = ok(client.post("/ingestion/streams/sensor_stream/replay/enqueue", json={"records": [{"asset_id": "C-1"}], "idempotency_key": "small-once"}), "enqueue small replay", 202)
result = ok(client.post("/ingestion/workers/run-next", json={"job_id": job["job"]["id"]}), "run small replay")
check(result["run"]["records_out"] == 1 and len(stream_rows(job["run"]["id"])) == 1, "a one-record replay writes one record")

print(f"stream replay bounds: {passed} checks passed; replay of {CORPUS} records took {bulk_count} statements (ceiling {STATEMENT_CEILING}).")
tmpdir.cleanup()
