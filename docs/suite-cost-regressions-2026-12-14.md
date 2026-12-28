# Suite-cost regressions found 2026-12-14

The suite-cost census is bound to the migration head, so it is only re-taken when a migration lands.
It was last taken at `0069_agent_tool_project` on 2026-12-13. Taken again at
`0070_legacy_automation_project`, 44 route+method pairs repeat a statement shape more often than
that baseline recorded. None of them is touched by the change that moved the head; they arrived
with the rounds merged in between, which no census saw.

The baseline was re-recorded at 0070 so the head-bound gate holds, which carries these values as
debt. They are listed here so the debt is named rather than absorbed, and are condition K10 of
`GOAL_CONTINUOUS.md`. Worst repeat is the most times one statement shape runs in one request.

| Route | Worst repeat at 0069 | At 0070 |
| --- | --- | --- |
| `POST /ontology/health/run` | 2 | 1000 |
| `POST /api/v1/streams/processors/{processor_id}/process` | 3 | 1000 |
| `POST /pipeline-builder/graphs/{graph_id}/deliver` | 5 | 1000 |
| `GET /notepad/documents/{document_id}/render` | 4 | 20 |
| `POST /decision/evaluate` | 2 | 13 |
| `POST /decision/scenarios` | 2 | 10 |
| `GET /jobs/summary` | 13 | 20 |
| `GET /system/event-consistency` | 4 | 10 |
| `POST /investigations/{investigation_id}/hypotheses` | 0 | 6 |
| `POST /investigations/{investigation_id}/evidence` | 0 | 5 |
| `GET /analytics/contour` | 2 | 6 |
| `GET /analytics/fusion` | 2 | 6 |
| `GET /analytics/quiver` | 2 | 6 |
| `GET /ontology/change-sets` | 0 | 4 |
| `GET /vertex/graphs` | 3 | 7 |
| `GET /apps/workshop/{module_id}/render` | 0 | 3 |
| `GET /marketplace` | 0 | 3 |
| `GET /object-views` | 3 | 6 |
| `GET /reliability/data-contracts` | 0 | 3 |
| `POST /agents` | 0 | 3 |
| `POST /cipher/bulk-transform` | 2 | 5 |
| `POST /investigations` | 2 | 5 |
| `POST /logic-functions` | 0 | 3 |
| `GET /aip/assist/sources/suggest` | 0 | 2 |
| `GET /lineage/dataset/{dataset_id}/staleness` | 2 | 4 |
| `GET /tenancy/projects` | 0 | 2 |
| `POST /api/v1/ontology/contracts/bind` | 0 | 2 |
| `POST /api/v1/ontology/contracts/validate` | 0 | 2 |
| `POST /graph/neighbors` | 3 | 5 |
| `POST /graph/shortest-path` | 5 | 7 |
| `POST /investigations/{investigation_id}/report` | 0 | 2 |
| `POST /object-sets/search-around` | 3 | 5 |
| `POST /ontology-functions/{function_id}/run` | 0 | 2 |
| `POST /ontology-package-installations/{installation_id}/rollback` | 4 | 6 |
| `POST /ontology/revisions/capture` | 0 | 2 |
| `GET /entity-resolution/jobs/{job_id}/candidates` | 2 | 3 |
| `GET /ontology-packages` | 2 | 3 |
| `POST /apps/workshop` | 2 | 3 |
| `POST /ops/incidents` | 3 | 4 |
| `POST /pipelines` | 2 | 3 |
| `POST /pipelines/{pipeline_id}/run` | 4 | 5 |
| `POST /vertex/templates` | 3 | 4 |
| `PUT /aip/agents/{agent_id}/tools` | 2 | 3 |
| `PUT /fusion/sheets/{sheet_id}/cells` | 5 | 6 |

Three routes the 0069 census never saw arrived above the ceiling of 6:

| Route | Worst repeat at 0070 |
| --- | --- |
| `POST /domains/maintenance/bootstrap` | 20 |
| `POST /domains/sentinel/bootstrap` | 13 |
| `POST /classification/compute-data` | 7 |

## Driven back, 2026-12-22

| Route | Was | Now | How |
| --- | --- | --- | --- |
| `POST /ontology/health/run` | 1000 | 1 | Every type's objects come from one statement ordered by type, folded type by type, in place of a statement per type. `test_ontology_health_type_bounds.py` now allows 60 statements for 1,000 types, not 1,060. |
| `GET /jobs/summary` | 20 | 1 | Reaping stale jobs reads the running jobs' leases 500 jobs a query, not one query per running job. `test_jobs_summary_bounds.py` no longer allows two statements per running job. |
| `GET /notepad/documents/{document_id}/render` | 20 | 1 | The counts every table and count-metric block needs come from one grouped query, and each table's first five ids from one windowed query. `test_notepad_block_bounds.py` checks that no statement shape runs once per block. |
| `POST /api/v1/streams/processors/{processor_id}/process` | 1000 | 1 (join inputs read 3 times per batch) | A join batch reads its inputs, candidates, receipts and records once and matches each event in memory (design section 1). 1,000 join events: 7,621 statements before, 189 after. `test_stream_join_batched.py` runs 13 cases through the old and new paths and compares outputs in order, receipts and run counters. |
| `POST /pipeline-builder/graphs/{graph_id}/deliver` | 1000 | at most 1 per 250 objects | Superseded intervals are closed for the whole delivery at once, in one UPDATE per boundary and 250 objects (design section 2); `hydrate_objects` does the same. `test_object_interval_batched.py` compares every event's interval with the one-by-one close, including a batch that fails part way and is committed. |

Not yet driven back, and why:

The stream join and delivery routes were driven back on 24 December, after approval, as
[DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md](DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md) describes.

- ~~`POST /decision/evaluate` and `POST /decision/scenarios` repeat a read once per batch of 500 objects.~~ Driven back on 25 December; see below.
- `POST /domains/maintenance/bootstrap` and `GET /system/event-consistency` repeat SQLite schema introspection (`PRAGMA table_info`, `sqlite_master`), which production PostgreSQL does not run.

## Driven back, 2026-12-25 (plan item C3)

Measured against `docs/suite-cost-baseline.json` (census of 24 December at
`0073_submission_measured_metrics`) by re-running the scripts that produced each worst value
through `oms/measure_suite_cost.py --only`. The baseline file itself is left for the next full
census. "Now" is the worst repeat any of those scripts produced after the change.

| Route | Was | Now | How |
| --- | --- | --- | --- |
| `POST /apps/workshop/{module_id}/resolve` | 26 | 5 | `session_pins.get` keeps an object type the request looked up for the rest of the request. `Session.get` holds only weak references, so each variable, and in `object_property` each object, read the type again. What is left is one read per variable, by design. |
| `POST /apps/workshop/{module_id}/render-live` | 25 | 5 | As above. |
| `POST /apps/workshop/{module_id}/event` | 22 | 5 | As above. |
| `POST /apps/carbon/{workspace_id}/open/{module_id}` | 25 | 5 | As above, through the Workshop and Slate runtimes it calls. |
| `POST /apps/carbon/{workspace_id}/navigate` | 22 | 5 | As above. |
| `POST /apps/slate/{app_id}/event` | 8 | 5 | As above; Slate's `_readable_type` read the type once per query. |
| `POST /apps/slate/{app_id}/resolve` | 7 | 5 | As above. |
| `POST /apps/slate/{app_id}/render` | 7 | 5 | As above. |
| `POST /analytics/fusion/{workbook_id}/evaluate` | 7 | 3 | As above, once per formula. |
| `POST /decision/evaluate` | 13 | 2 | A filtered scope is one statement whose rows are fetched in batches (`yield_per`, half a batch at a time, so the identity map holds one batch as before), in place of one keyset query per batch. |
| `POST /decision/scenarios` | 10 | 6 | Creating a scenario checks every referenced object, then passes what it read to the run (`known_objects`), which read them all again. The 6 left is the 500-id batching of 3,000 objects in `test_scenario_propagation_bounds.py`. |
| `GET /domains/sentinel/summary` | 10 | 0 | The ten per-type counts come from one grouped statement. |
| `GET /ui-state/pipeline/{graph_id}/nodes/{node_id}/details` | 8 | 3 | The route validates and runs the graph several times; every input dataset and output object type the graph names is read once (`session_pins.prefetch`) and kept, and an output type with no profile is remembered as having none. |
| `PATCH /pipeline-builder/graphs/{graph_id}/nodes/{node_id}` | 8 | 3 | As above. |
| `POST /agents/{agent_id}/sessions` | 8 | 4 | An object's explanation read its rules twice (score, then rule results); it reads them once, and a decision context shares one read per object type across all its objects. |
| `POST /project/import` | 94 | 5 | Before each table's rows are upserted, which of their ids exist is read 500 ids a statement (`_prefetched`), in place of one read per row. 101 of the import's upsert loops use it. |

Regression tests: `test_app_object_type_reads_bounds.py`, `test_decision_k10_bounds.py` and
`test_k10_lookup_bounds.py`. Each runs the old path (switched back, or reproduced in the test)
and the new one on the same data, and checks that the answers are the same and that the repeat
is gone. They found one place where "the same" needed care: the import's session does not
autoflush, so an id repeated within one table of a snapshot was, and still is, added twice and
refused at the flush.

Looked at and left on 25 December:

- `POST /pipeline-builder/workers/run-next`, `POST /aip/agents/workers/run-next`,
  `POST /ingestion/workers/run-next` (7–13): the repeat is the job lease, re-read at each
  heartbeat and at completion. That re-read is the fencing check against another worker taking
  the lease; caching it would weaken fencing.
- `POST /api/v1/agents/tasks/{task_id}/cancel` (13): spread over several job reads in
  `aip_agents.py`, which another change is editing in this round.
- `GET /runtime/observability/summary` (20): the repeat is the one-time backfill of
  observations for jobs that have none, one savepoint per job so a concurrent summary cannot
  fail the request. It runs once per job, ever.
- `POST /classification/compute-data`, `GET /vertex/graphs`, `POST /graph/shortest-path` (7):
  already 500 ids a statement, or one statement per search level; the values come from
  bounds tests with thousands of rows.
- Bootstrap, demo and reset routes, `GET /health/ready`, `GET /system/migrations`,
  `GET /system/schema-health`, `GET /ui-state/validation`, `GET /project/export`,
  `POST /logic-functions/{logic_id}/run` and `POST /scenarios/asset-reliability/run-triage`:
  the repeat is SQLite schema introspection (`PRAGMA table_info`, `sqlite_master`).
- Found while testing, not in the census: a `link_count` filter on `POST /decision/evaluate`
  counted each object's links with its own statement (2,769 statements for 3,000 objects). It
  did so before this change too. **Fixed 2026-12-28 (G3 of PLAN_EVALS_ROUND_2026-12-28):** the
  scope scan reads its rows in batches and counts each batch's links with one grouped statement
  per `link_count` expression (a UNION of the two ends, so a self-link counts once). One
  outgoing filter over 3,000 objects now makes 11 statements in all, from 2,774; the evaluation
  is the per-object one in every case `oms/test_decision_link_count_bounds.py` tries (both
  directions and either, with and without a link type, nested under and/or/not, inactive
  objects included or not). Scoring the kept objects still counts per object, at most `limit`.


## New over the ceiling, 2026-12-25 (plan item A1)

`POST /aip/agents/{agent_id}/invoke` measured a worst repeat of 20 in the census at
`0077_spt_snapshot_project`, up from 2. When an agent answers through a language model, each
tool call the model makes is its own search, so one statement shape (the object search's
count) repeats once per call. The repeat is bounded by the tool loop's cap of 20 calls per
answer, not by the size of the data, and it is 2 again for an agent that answers by keyword.
The object type each call read was read again every call as well; `ontology_tools` now pins it
for the request (`session_pins`), so the census showed 20 for that shape too before the fix and
the count shape after it. Batching the model's calls would change what the model sees, so this
one is held rather than driven back. Over the ceiling in the 2026-12-25 census: 41 pairs, down
from 44.

## New over the ceiling, 2026-12-28 (PLAN_EVALS_ROUND items N2 and F1)

The census at `0079_agent_versions` has 43 pairs over the ceiling, up from 41. Two are new, and
both repeat once per unit of work the caller asked for, a number the request bounds:

- `POST /eval-suites/{suite_id}/run`, worst repeat 10. A model-mode run invokes the agent once
  per case and iteration, and each invocation reads its project and provider again. The number
  of invocations is capped at 200 per run (N2). Reading the provider once per run would hide a
  provider disabled in the middle of a run, so this is held.
- `POST /connections/webhooks/{webhook_id}/invoke-side-effect`, worst repeat 100. A live webhook
  claims each queued delivery with one conditional `UPDATE` before it sends it, which is what
  keeps two workers from sending the same delivery. The test that sends the maximum of 100
  parameter sets (F1 finding 6) makes 100 claims. Each claim is one network attempt, so the
  repeat follows the deliveries, not the data.

`GET /ontology/validate` measured 12 in the same census: the integrity check read each object
type's profile once per type with objects. It now reads every profile in one statement, and the
census is back to its baseline for it.
