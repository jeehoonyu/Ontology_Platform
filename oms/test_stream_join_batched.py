"""The batched stream join emits what the per-event join emitted.

DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23 section 1, PLAN_MIDTERM_2026-12-24 P3.
Each case runs one sequence of publishes and processing runs twice, through the per-event
join (`stream_processing.JOIN_BATCHING = False`, the code that ran before) and through the
batched one, on separate streams and processors of one database. The emitted outputs in
their order, the run counters and the pair receipts must be the same. The cases cover inner,
left, right and full joins; ties in event time; a pair whose two records fall in one batch,
in two batches, and in one batch in reverse order; a tolerance of 0; a late record under
each late policy; a record without a join key; and a re-run with nothing new. Then the
statement count for 1,000 join events in one batch is fixed.

  python oms/test_stream_join_batched.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'stream_join_batched.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402

import itertools  # noqa: E402
import types  # noqa: E402

from app import stream_processing, streaming  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import DataAsset  # noqa: E402
from app.stream_processing import StreamJoinReceipt  # noqa: E402
from app.streaming import StreamRecord  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


# Waves of (side, event_ts, key, tag). Each wave is published, then processed `runs` times.
WAVES = [
    [("L", 100, "A", "l1"), ("R", 100, "A", "r1"), ("R", 100, "A", "r2"), ("L", 100, "B", "l2")],  # ties, same batch
    [("R", 103, "A", "r3"), ("L", 104, "C", "l3"), ("R", 110, "C", "r4")],                          # across batches
    [("R", 120, "D", "r5"), ("L", 121, "D", "l4"), ("L", 121, "D", "l5"), ("R", 126, "D", "r6")],  # reverse order
    [("L", 90, "A", "late1"), ("R", 119, "D", "late2"), ("L", 130, None, "nokey")],                # late; no key
    [("L", 140, " e ", "l6"), ("R", 140, "e", "r7"), ("R", 145, "E", "r8")],                        # normalised keys
    [],                                                                                              # nothing new
]


def deterministic_ids(prefix):
    """Stream record ids and publish times that sort in publish order in both runs of a case.

    Matches with equal event times are ordered by record id. Random ids would order them
    differently in the two runs for reasons that have nothing to do with the join."""
    counter = itertools.count()
    streaming.uuid = types.SimpleNamespace(uuid4=lambda: types.SimpleNamespace(hex=f"{prefix}{next(counter):08d}"))
    # Records are taken in created_at order, stamped in whole seconds; a publish that crosses a
    # second boundary in one run and not the other would change the batches, not the join.
    clock = itertools.count(1_000_000)
    streaming._now = lambda: next(clock)


def run_case(prefix, batched, *, join_type, tolerance, late_policy, max_batch):
    stream_processing.JOIN_BATCHING = batched
    deterministic_ids(f"case{prefix}")
    left, right, output = f"{prefix}_left", f"{prefix}_right", f"{prefix}_out"
    ok(client.post("/data-assets", json={"id": output, "project_id": "default", "display_name": output,
                                         "kind": "dataset", "asset_schema": {}, "records": []}), f"{prefix}: output")
    for stream_id in (left, right):
        ok(client.post("/streams", json={"id": stream_id, "project_id": "default", "display_name": stream_id,
                                         "schema": {"event_ts": "number", "key": "string"}}), f"{prefix}: {stream_id}")
    ok(client.post("/api/v1/streams/processors", json={
        "id": prefix, "project_id": "default", "stream_id": left, "join_stream_id": right,
        "display_name": prefix, "timestamp_field": "event_ts", "partition_key_field": "key",
        "allowed_lateness_seconds": 5, "late_policy": late_policy, "join_type": join_type,
        "join_left_key": "key", "join_right_key": "key", "join_time_tolerance_seconds": tolerance,
        "target_asset_id": output, "max_batch_records": max_batch, "max_backlog_records": 1000,
    }), f"{prefix}: processor", 201)
    runs = []
    for wave in WAVES:
        for side, ts, key, tag in wave:
            payload = {"event_ts": ts, "tag": tag, **({"key": key} if key is not None else {})}
            ok(client.post(f"/streams/{left if side == 'L' else right}/publish", json={"records": [payload]}), f"{prefix}: {tag}")
        for _ in range(3):
            result = ok(client.post(f"/api/v1/streams/processors/{prefix}/process", json={}), f"{prefix}: process")
            runs.append({name: result.get(name) for name in ("records_processed", "records_late", "records_quarantined",
                                                             "joins_emitted", "outer_joins_emitted", "status")})
    db = SessionLocal()
    tags = {row.id: (row.payload or {}).get("tag") for row in db.query(StreamRecord).filter(StreamRecord.stream_id.in_([left, right]))}
    records = list(db.get(DataAsset, output).records or [])
    receipts = sorted((tags.get(row.left_record_id), tags.get(row.right_record_id), row.join_key, row.left_event_time,
                       row.right_event_time) for row in db.query(StreamJoinReceipt).filter(StreamJoinReceipt.processor_id == prefix))
    db.close()
    outputs = [(item.get("match_status"), item.get("join_key"), tags.get(item.get("left_record_id")),
                tags.get(item.get("right_record_id")), item.get("left_event_time"), item.get("right_event_time"),
                (item.get("left") or {}).get("tag"), (item.get("right") or {}).get("tag")) for item in records]
    return {"outputs": outputs, "runs": runs, "receipts": receipts}


cases = [(join_type, tolerance, late_policy, max_batch)
         for join_type in ("inner", "left", "right", "full")
         for tolerance, late_policy, max_batch in ((5, "quarantine", 2), (0, "drop", 100), (5, "drop", 3), (5, "accept", 1))
         if late_policy != "accept" or join_type == "inner"]   # outer joins refuse late records being accepted
for index, (join_type, tolerance, late_policy, max_batch) in enumerate(cases):
    label = f"{join_type} join, tolerance {tolerance}, late {late_policy}, batch {max_batch}"
    before = run_case(f"perevent{index}", False, join_type=join_type, tolerance=tolerance, late_policy=late_policy, max_batch=max_batch)
    after = run_case(f"batched{index}", True, join_type=join_type, tolerance=tolerance, late_policy=late_policy, max_batch=max_batch)
    check(before["outputs"] == after["outputs"], f"P3: {label}: the same outputs in the same order",
          list(zip(before["outputs"], after["outputs"])))
    check(before["receipts"] == after["receipts"], f"{label}: the same pair receipts", (before["receipts"], after["receipts"]))
    check(before["runs"] == after["runs"], f"{label}: the same run counters", list(zip(before["runs"], after["runs"])))
    if join_type == "inner" and tolerance == 5 and late_policy == "quarantine":
        pairs = {(output[2], output[3]) for output in before["outputs"]}
        check({("l1", "r1"), ("l1", "r2"), ("l1", "r3"), ("l4", "r5"), ("l5", "r5"), ("l4", "r6"), ("l5", "r6")} <= pairs,
              "the scenario does emit pairs within one batch, across batches and in reverse order", pairs)
        check(("l3", "r4") not in pairs, "and keeps a pair 6 seconds apart out of a 5-second tolerance", pairs)
stream_processing.JOIN_BATCHING = True
deterministic_ids("bulk")

# --- Statement count for 1,000 join events in one batch ------------------------------------------------


class StatementCount:
    def __init__(self):
        self.statements = []

    def __enter__(self):
        self._listener = lambda conn, cursor, statement, *rest: self.statements.append(statement)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


def bulk_run(prefix, batched):
    """1,000 join events over 10 keys in one batch; each left record meets its right twin."""
    stream_processing.JOIN_BATCHING = batched
    deterministic_ids(prefix)
    ok(client.post("/data-assets", json={"id": f"{prefix}_out", "project_id": "default", "display_name": prefix,
                                         "kind": "dataset", "asset_schema": {}, "records": []}), f"{prefix} output")
    for side in ("left", "right"):
        ok(client.post("/streams", json={"id": f"{prefix}_{side}", "project_id": "default", "display_name": side,
                                         "schema": {"event_ts": "number", "key": "string"}}), f"{prefix} {side}")
    ok(client.post("/api/v1/streams/processors", json={
        "id": prefix, "project_id": "default", "stream_id": f"{prefix}_left", "join_stream_id": f"{prefix}_right",
        "display_name": prefix, "timestamp_field": "event_ts", "partition_key_field": "key",
        "allowed_lateness_seconds": 1000, "late_policy": "accept", "join_left_key": "key", "join_right_key": "key",
        "join_time_tolerance_seconds": 5, "target_asset_id": f"{prefix}_out", "max_batch_records": 2000,
        "max_backlog_records": 5000,
    }), f"{prefix} processor", 201)
    for side in ("left", "right"):
        ok(client.post(f"/streams/{prefix}_{side}/publish",
                       json={"records": [{"event_ts": n, "key": f"k{n % 10}", "tag": n} for n in range(500)]}), f"{prefix} publish {side}")
    with StatementCount() as counted:
        result = ok(client.post(f"/api/v1/streams/processors/{prefix}/process", json={}), f"{prefix}: process 1,000 join events")
    check(result["records_processed"] == 1_000 and result["joins_emitted"] == 500, f"{prefix}: every left record meets its right twin", result)
    input_reads = sum(1 for statement in counted.statements
                      if statement.lstrip().upper().startswith("SELECT") and "FROM stream_join_inputs" in statement)
    return len(counted.statements), input_reads


per_event_total, per_event_reads = bulk_run("bulkperevent", False)
batched_total, batched_reads = bulk_run("bulkbatched", True)
stream_processing.JOIN_BATCHING = True
print(f"1,000 join events: per-event {per_event_total} statements ({per_event_reads} input reads), "
      f"batched {batched_total} ({batched_reads})")
check(per_event_reads >= 1_000, "the per-event join read the inputs at least once per event", per_event_reads)
check(batched_reads <= 10, "P3: the batched join reads them a few times per batch", batched_reads)
check(batched_total <= 250, "and the whole run takes at most 250 statements for 1,000 events", batched_total)

print(f"stream join batched: {passed} checks passed")
