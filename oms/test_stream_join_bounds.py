"""A stream join reads its matches' receipts and records in batches.

When a record arrives on one side of a cross-stream interval join, every record on the other
side with the same key inside the time tolerance is a match. Each match was checked for an
existing pair receipt with its own query and its record read with another, and an outer join
read each unmatched record with its own query when a watermark finalized it. Those are now
read 500 ids a query, so a hot join key with a thousand matches costs a few statements rather
than two thousand. Measured as the number of statements, and checked against the pairs,
receipts and outputs worked out here.

Run from the repository root:  python oms/test_stream_join_bounds.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stream_join_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import DataAsset  # noqa: E402
from app.stream_processing import StreamJoinOuterReceipt, StreamJoinReceipt  # noqa: E402

client = TestClient(app)
CORPUS = 1_000
STATEMENT_CEILING = 80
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


ok(client.post("/data-assets", json={"id": "join_output", "project_id": "default", "display_name": "Join output",
                                     "kind": "dataset", "asset_schema": {}, "records": []}), "create output")
for stream_id in ("signals", "orders"):
    ok(client.post("/streams", json={"id": stream_id, "project_id": "default", "display_name": stream_id,
                                     "schema": {"event_ts": "number", "asset_id": "string"}}), f"create {stream_id}")
ok(client.post("/api/v1/streams/processors", json={
    "id": "hot_join", "project_id": "default", "stream_id": "signals", "join_stream_id": "orders",
    "display_name": "Hot key join", "timestamp_field": "event_ts", "allowed_lateness_seconds": 0,
    "late_policy": "quarantine", "join_left_key": "asset_id", "join_right_key": "asset_id",
    "join_time_tolerance_seconds": 5, "join_type": "full", "target_asset_id": "join_output",
    "max_batch_records": 5_000, "max_backlog_records": 100_000,
}), "create join processor", 201)


def publish(stream_id, rows, label):
    ok(client.post(f"/streams/{stream_id}/publish", json={"records": rows}), label)


def process(label):
    return ok(client.post("/api/v1/streams/processors/hot_join/process", json={}), label)


def pairs():
    with SessionLocal() as db:
        return {(row.left_record_id, row.right_record_id) for row in db.query(StreamJoinReceipt)}


def record_ids(stream_id):
    from app import streaming
    with SessionLocal() as db:
        return {row.payload.get("work_order") or row.payload.get("signal"): row.id
                for row in db.query(streaming.StreamRecord).filter(streaming.StreamRecord.stream_id == stream_id)}


# A thousand orders on one key wait with no signal to match.
publish("orders", [{"event_ts": 100, "asset_id": "HOT", "work_order": f"WO-{i:05d}"} for i in range(CORPUS)], "publish orders")
first = process("process orders")
check(first["records_processed"] == CORPUS and first["joins_emitted"] == 0, "orders wait unmatched", first)

# One signal on that key matches all of them at once.
publish("signals", [{"event_ts": 101, "asset_id": "HOT", "signal": "S-1"}], "publish first signal")
with StatementCount() as counted:
    matched = process("process first signal")
hot_count = counted.count
check(matched["joins_emitted"] == CORPUS, "the signal pairs with every order", matched["joins_emitted"])
check(hot_count <= STATEMENT_CEILING, "a hot-key match stays bounded", hot_count)
orders = record_ids("orders")
signals = record_ids("signals")
check(pairs() == {(signals["S-1"], order_id) for order_id in orders.values()}, "one receipt per pair")

# A second signal pairs with the same orders; the first signal's receipts are not repeated.
publish("signals", [{"event_ts": 102, "asset_id": "HOT", "signal": "S-2"}], "publish second signal")
with StatementCount() as counted:
    second = process("process second signal")
check(second["joins_emitted"] == CORPUS and counted.count <= STATEMENT_CEILING, "a second signal pairs once with each order", (second["joins_emitted"], counted.count))
signals = record_ids("signals")
check(pairs() == {(signal_id, order_id) for signal_id in signals.values() for order_id in orders.values()}, "every pair has exactly one receipt")
with SessionLocal() as db:
    output = db.get(DataAsset, "join_output").records
    matched_rows = [row for row in output if row["match_status"] == "MATCHED"]
    check(len(matched_rows) == 2 * CORPUS and len({row["_stream_join_id"] for row in matched_rows}) == 2 * CORPUS, "each pair is output once", len(matched_rows))
    by_order = {row["right"]["work_order"]: row for row in matched_rows if row["left"]["signal"] == "S-1"}
    check(all(by_order[f"WO-{i:05d}"]["right_record_id"] == orders[f"WO-{i:05d}"] for i in range(CORPUS)), "each output carries its order's record")

# A thousand signals on another key never match, and one watermark finalizes them all.
publish("signals", [{"event_ts": 200, "asset_id": "COLD", "signal": f"C-{i:05d}"} for i in range(CORPUS)], "publish cold signals")
process("process cold signals")
with StatementCount() as counted:
    closed = ok(client.post("/api/v1/streams/processors/hot_join/watermarks", json={"side": "right", "join_key": "COLD", "watermark": 300}), "close cold signals")
outer_count = counted.count
check(closed["outer_joins_emitted"] == CORPUS, "every cold signal is finalized unmatched", closed["outer_joins_emitted"])
check(outer_count <= STATEMENT_CEILING, "finalizing unmatched records stays bounded", outer_count)
signals = record_ids("signals")
with SessionLocal() as db:
    receipts = {row.record_id for row in db.query(StreamJoinOuterReceipt).filter(StreamJoinOuterReceipt.join_key == "COLD")}
    check(receipts == {signals[f"C-{i:05d}"] for i in range(CORPUS)}, "one outer receipt per cold signal")
    unmatched = [row for row in db.get(DataAsset, "join_output").records if row["match_status"] == "LEFT_UNMATCHED"]
    check(sorted(row["left"]["signal"] for row in unmatched) == [f"C-{i:05d}" for i in range(CORPUS)], "each cold signal is output with its payload")
again = ok(client.post("/api/v1/streams/processors/hot_join/watermarks", json={"side": "right", "join_key": "COLD", "watermark": 300}), "repeat watermark")
check(again["outer_joins_emitted"] == 0, "a repeat watermark finalizes nothing again")

print(f"stream join bounds: {passed} checks passed; {CORPUS} matches took {hot_count} statements, "
      f"finalizing {CORPUS} unmatched took {outer_count} (ceiling {STATEMENT_CEILING}).")
tmpdir.cleanup()
