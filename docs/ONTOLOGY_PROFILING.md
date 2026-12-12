# Data-confirmed ontology drafting

Three additions help turn raw datasets into an ontology an AI agent can work with, and
each one checks the data itself rather than trusting column names.

The logic lives in `oms/app/ontology_profiling.py`. It is plain Python, reads only
records already stored in the platform, and needs no network or model call, so it runs
the same way on a self-hosted install.

## 1. Column profiles in Ontology Generator drafts

`POST /ontology-generator/drafts` now attaches a `profile` to every property and a
`profile_summary` to the draft:

| Field | Meaning |
|---|---|
| `distinct`, `distinct_ratio`, `missing` | Value counts over the stored rows (first 100,000). |
| `candidate_key` | Every row has a value and no value repeats. |
| `enum_values` | At most 20 distinct values, repeated enough to be a category. |
| `empty` | No row has a value (blank text counts as empty). |
| `suggested_base_type`, `date_format` | Text that is really a boolean, integer, long, double, date or timestamp. |

Text with leading zeros (`00123`) stays text, because it is an identifier. Slash dates
get a format only when one value shows the order (a day above 12); `03/04/2026` alone
claims nothing.

The draft's validation gains a `hints` list with `EMPTY_COLUMN`,
`TEXT_HOLDS_TYPED_VALUES` and `ENUM_CANDIDATE`. Hints never change the validation status
or the stored base types, so a draft that applied before still applies. Plural names
also follow English rules now (`Company` becomes `Companies`).

## 2. Link suggestions confirmed by a join

`POST /ontology-generator/link-suggestions`

```json
{"project_id": "default", "asset_ids": ["holdings", "securities"], "min_containment": 0.95}
```

A link from `source.field` to `target.key` is suggested only when `key` is a candidate
key of the target and at least `min_containment` of the field's distinct values occur in
it. Values compare loosely across formats, so `"5"` from a CSV joins `5` from JSON. Each
suggestion reports the evidence: `containment`, `matched_values`, `rows_joined`,
`unmatched_sample`, `cardinality` and a `confidence`:

- `high`: every value joins and the names agree (`fund_id` to the `funds` dataset, or the same non-generic column name).
- `medium`: the names agree, or every value joins and the values are not small integers.
- `low`: small integers or single values that would match almost any numbered key. Returned only with `include_weak`.

The route is read-only. It needs `view` on the project, returns 404 for an unknown
dataset and 409 for a dataset that belongs to another project.

## 3. Answerability pre-flight for agents

The MCP tool `check_ontology_answerable` takes a question and reports which of its terms
the ontology covers (object types, properties, link types, action types), the coverage
share, the object types to start from, and whether coverage meets the threshold
(default 0.5). An agent can call it before planning a query, and say plainly what is
missing instead of guessing.

## MCP tools keep to the caller's projects

Every MCP tool now applies the caller's project scope, the same way `/mcp/context` does.
Search lists only visible object types and datasets, reads of another project's objects
or datasets return 404, and creating or changing an object type outside the caller's
edit scope returns 403.

## Credit

The approach follows ideas from [NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology),
licensed under Apache-2.0: profiling columns before modelling, confirming foreign keys
against the data instead of names, and checking whether a question is answerable before
querying. No code was copied; this is an independent implementation for this platform.

Tests: `python oms/test_ontology_profiling.py`.
