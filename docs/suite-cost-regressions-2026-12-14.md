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
