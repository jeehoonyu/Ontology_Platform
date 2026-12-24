# Design · Batched stream joins and batched interval closes

23 December 2026 · Status: **implemented 24 December 2026**, after approval ("Merge them if tests pass")

Both fixes landed as described, with three refinements found while building them:

- **Interval closes.** Events added in the batch are closed when each write arrives, from an
  index built once, rather than at exit; the result is the same as the per-write walk and the
  code needs no second pass. Stored rows keep every boundary an object's writes recorded, in
  order, not only the first, because a stored open interval can start between two of the
  batch's boundaries and today's second `UPDATE` closes it. Events the batch indexed are kept
  out of the stored `UPDATE`. If the block raises, the closes recorded so far are still
  applied before the error propagates, because a backfill records the failure and commits
  what was written. The bulk `UPDATE` takes 250 objects a statement.
- **Stream joins.** The candidate read is also bounded by the keys and times of inputs that
  already existed for the batch's records, since those are matched with their own stored
  values. The per-event functions stay as the reference behind
  `stream_processing.JOIN_BATCHING`, which the comparison test switches off.
- **Order of equal event times.** Matches are sorted by (`event_time`, `record_id`) in Python,
  where the per-event query sorted in SQL. For record ids, which are lower-case hex, the two
  orders agree on SQLite and on PostgreSQL collations; for other ids a non-C PostgreSQL
  collation could order ties differently.

Measured: 1,000 join events, 7,621 statements before and 189 after; 1,000 updated objects,
1,000 interval `UPDATE`s before and at most 4 after.

Two routes of condition K10 in `GOAL_CONTINUOUS.md` still run one statement shape about
once per record. [suite-cost-regressions-2026-12-14.md](suite-cost-regressions-2026-12-14.md)
left both because each fix changes how records are matched or saved:

| Route | Worst repeat at 0069 | At 0070 | Where the repeat is |
| --- | --- | --- | --- |
| `POST /api/v1/streams/processors/{processor_id}/process` | 3 | 1000 | `stream_processing._join_input`, `_emit_join_pairs`, `_join_matches`, run once per event |
| `POST /pipeline-builder/graphs/{graph_id}/deliver` | 5 | 1000 | `ontology_runtime_v1._close_prior_interval`, one `UPDATE` per updated object |

This document proposes a fix for each, states what must not change, and says how a test
would show that it did not. Approving it means approving the behaviour described under
"What stays the same"; the code would follow in one PR into `dev`.

## 1. Stream joins

### What happens now

`execute_batch` takes up to `max_batch_records` (at most 10,000) unprocessed records in
order (`created_at`, `stream_id`, `sequence`, `id`). For each record of a join processor it:

1. reads the record's `StreamJoinInput` by `record_id`, and if there is none, inserts one and
   flushes it (`_join_input`): one `SELECT`, and for a new record one `INSERT`;
2. reads the current record again with `db.get` (`_emit_join_pairs`);
3. reads every opposite-side input with the same `join_key` whose `event_time` lies within
   `join_time_tolerance_seconds` (`_join_matches`): one `SELECT`;
4. reads which of those pairs already have a `StreamJoinReceipt`, and the opposite records,
   500 ids a query.

So a batch of N join events runs about 4N statements. The order matters in one way: because
step 1 flushes before step 3, event *k* sees the inputs of events 1 to *k*-1 of the same run.
A pair is therefore emitted once, by whichever of its two records is processed second, and
the receipt keeps a later run from emitting it again.

### Proposal

Process the batch's join events in two passes, keeping the per-event order in memory.

1. **Inputs.** Read the existing `StreamJoinInput` rows for all the batch's record ids, 500
   ids a query. Create the missing ones in memory, in record order, and add them all before
   one flush.
2. **Candidates.** Read every input of this processor whose `join_key` is one of the batch's
   keys and whose `event_time` lies within [smallest batch event time − tolerance, largest +
   tolerance], 500 keys a query. Rows that existed before the batch are tagged `prior`.
3. **Matching, in memory.** Walk the batch's events in the same order as today. Event *k*'s
   matches are the opposite-side candidates with its key and within tolerance that are either
   `prior` or belong to batch events 1 to *k*-1 — exactly the rows today's flushed query sees.
   Sort them by (`event_time`, `record_id`), as `_join_matches` does.
4. **Receipts and records.** Read the receipts for every candidate pair, and the stream
   records for every record id involved, each 500 ids a query, once for the batch.
5. Emit outputs and add receipts exactly as today.

The batch then runs a fixed number of statements per 500 keys or ids, not about four per
event.

### What stays the same

- The set of emitted pairs, their `_stream_join_id`, their order in the output dataset, and
  the receipts, for any sequence of runs.
- An event that is quarantined, dropped as late, or has no join key takes no part in
  matching, as today, because the walk in step 3 applies the same checks first.
- Outer joins (`_emit_outer_unmatched`), compaction and the watermark are untouched; they run
  after the loop as today.

### Concurrency

Today's per-event query could, in principle, see rows another run committed in the middle of
this run. That cannot happen for one processor: `execute_batch` locks the processor row
`FOR UPDATE` on PostgreSQL, and SQLite serializes writers, so two runs of the same processor
never overlap. The batched read sees the same rows as the per-event reads. If that lock were
ever removed, both versions would have the same race, and the receipt table's unique ids
would still stop a pair from being emitted twice.

### How a test shows it

A new `test_stream_join_batched.py` would run the same streams through the current
implementation and the batched one and compare emitted pairs, output order and receipts:
inner, left, right and full joins; ties in `event_time`; a pair whose two records fall in the
same batch, in different batches, and in the same batch in reverse order; a tolerance of 0;
a late record under each late policy; and a re-run over already-processed records. A bound
test like `test_ontology_health_type_bounds.py` would then fix the statement count for 1,000
events.

## 2. Interval closes on delivery

### What happens now

Every object write ends in `ontology_runtime_v1.record_object_change`. For an object's second
and later versions it calls `_close_prior_interval`, which:

1. walks every pending row in the session (`db.new`) and closes this object's open event
   added earlier in the same transaction, because `autoflush` is off and an `UPDATE` would not
   see it;
2. runs one `UPDATE object_change_events SET valid_to = boundary WHERE project_id, object_id,
   valid_to IS NULL, valid_from <= boundary`.

A delivery that updates N existing objects runs N such `UPDATE`s, and step 1 walks the whole
session N times, so its Python cost also grows with N².

### Proposal

A context manager, `ontology_runtime_v1.batched_interval_closes(db)`, that bulk writers enter
around their loop — `pipeline_builder_ops` delivery and `runtime.hydrate_objects` first.
Inside it, `_close_prior_interval` records `(project_id, object_id, boundary)` instead of
acting. On exit, before the caller flushes:

1. **Events added in this transaction.** Group the session's pending `ObjectChangeEvent`s by
   (`project_id`, `object_id`) once. For each object, order them by `object_version` and close
   each one at the next one's `valid_from`, where its own `valid_from` is not later. The last
   one stays open. This is what the per-call walk produces, since each new version closed the
   one before it.
2. **Events already stored.** For each object, the boundary is the first recorded boundary in
   the batch, which is what today's first `UPDATE` used. Group objects by boundary (a delivery
   writes them all with one `now`, so there is usually one group) and run one `UPDATE ... WHERE
   object_id IN (...)`, 500 ids a statement, with the same `valid_to IS NULL AND valid_from <=
   boundary` conditions.

Outside the context manager nothing changes: a single write closes its interval at once,
as today.

### What stays the same

- Every event's `valid_from`, `valid_to` and `transaction_time`, so `as_of_valid_time` and
  `as_of_transaction_time` answer exactly as before.
- An out-of-order correction still leaves an already-closed interval alone (the
  `valid_from <= boundary` condition is kept in both steps).
- The outbox events, snapshots and versions are untouched.

### Risks

- A bulk writer that reads `valid_to` inside its own loop would see the interval still open.
  None does today; the context manager's docstring would say so, and the test below reads it
  only after exit.
- An exception inside the block must not apply the closes. The context manager applies them
  only on a normal exit; on an exception the caller's rollback discards everything, as today.

### How a test shows it

`test_object_interval_batched.py` would write the same sequence of versions, including two
updates of one object in the same delivery and an out-of-order `valid_from`, once without and
once inside the context manager, and compare every event's interval. The existing valid-time
test (`test_valid_time.py`) and the stream interval-join test (`test_cross_stream_interval_join.py`)
would run unchanged. A bound test would fix the
statement count for a delivery that updates 1,000 objects.

## What is asked

Approve or change the two "What stays the same" lists. With approval, both fixes land in one
PR into `dev` with the tests above, and K10 drops these two routes. Without it, they stay
listed as known debt, which costs time on large batches but gives correct results.
