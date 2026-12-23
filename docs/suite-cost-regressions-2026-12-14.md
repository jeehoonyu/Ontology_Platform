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

Not yet driven back, and why:

A design for the first two, waiting for approval, is in [DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md](DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md).

- `POST /api/v1/streams/processors/{processor_id}/process` reads, for each event, its join input and its matches. The matches depend on rows the same run added a moment earlier and on rows other runs committed meanwhile, so batching them changes join semantics. That needs a design, not a rewrite at night.
- `POST /pipeline-builder/graphs/{graph_id}/deliver` closes each delivered object's open bitemporal interval with one UPDATE. That is in `ontology_runtime_v1`, the single path every object write takes. A batched close is possible, but it changes the core write path and wants its owner's review.
- `POST /decision/evaluate` and `POST /decision/scenarios` repeat a read once per batch of 500 objects. That is bounded by the data size, not per item.
- `POST /domains/maintenance/bootstrap` and `GET /system/event-consistency` repeat SQLite schema introspection (`PRAGMA table_info`, `sqlite_master`), which production PostgreSQL does not run.
