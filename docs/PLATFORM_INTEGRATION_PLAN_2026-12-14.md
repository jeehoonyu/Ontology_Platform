# Ontology Platform integration and release

Bring the local UI work together with the latest backend so users can review changes before applying them and trust what the workspace reports.

## In scope

- Preserve local edits and reuse `dev` for all four phases. Open one pull request from `dev` into `master` per phase.
- Verify draft selection makes no writes, Apply writes once, and restore names both revisions before confirmation.
- Check import counts, insertion on the chosen Pipeline edge, and Workshop save, preview and publish. Keep keyboard and touch controls usable.
- Reconcile browser evidence with current `dev`, refresh the three outdated UI reports and run the full CI workflow before merging.

## Starting evidence

The [last assessed master build](https://github.com/jeehoonyu/Ontology_Platform/actions/runs/49203302274) passed all 13 jobs. The local checkout was 218 commits behind. An isolated copy of `dev` with the UI edits passed 18 desktop browser tests. Full CI for the combined work remains unverified.

## Implementation sequence

**Release each phase separately.** Run the phase checks and full CI on the proposed changes. Resolve failures before merging. Verify the merge on `master`, sync `dev` and start the next phase. Use the [UI delivery plan](UI_DELIVERY_PLAN_2026-12-14.md) for the detailed interaction requirements.

### 1. Integrate and stabilize

Save a recoverable copy of the local work, including the new imports test. Apply the frontend changes to current `dev`. Keep its migration 0070 browser evidence, reconcile the renamed edge test and compare a fresh Playwright report with that baseline. The local baseline still refers to 0049.

Regenerate the inert control, table truncation and UI primitive reports. Verify the review, restore, import and edge scenarios above. Require a passing build and all 13 CI jobs before release.

### 2. Improve workspace navigation

Consolidate toolbar actions, fit the canvas to its contents and add a resizable bottom pane. Preserve selection and edits across layout changes. Test a wide graph, keyboard resizing, touch access and layout restoration after reload.

### 3. Improve Workshop authoring

Connect chart and map selections to dashboard filters. Show loading, failure and retry states for each widget. Verify that moving a widget preserves its binding and editing a draft leaves the published version unchanged.

### 4. Pilot the financial ontology

Use the [financial roadmap](https://github.com/jeehoonyu/Ontology_Platform/blob/codex/financial-ontology-roadmap/docs/FINANCIAL_ONTOLOGY_ROADMAP.md) to test which securities a story affected at a chosen date. Show the evidence for each reviewed link. Verify that later evidence and unreviewed candidates stay out of historical results.

## Release evidence

- [Phase 1](https://github.com/jeehoonyu/Ontology_Platform/pull/54) passed all 13 jobs. The local browser report recorded 721 passes and zero failures.
- [Phase 2](https://github.com/jeehoonyu/Ontology_Platform/pull/55) passed all 13 jobs, including a graph beyond the initial canvas and pane height restoration.
- [Phase 3](https://github.com/jeehoonyu/Ontology_Platform/pull/56) passed all 13 jobs, including dashboard filtering over 50,000 records and a published layout after draft edits.
- Follow the [historical replay guide](FINANCIAL_REPLAY.md) to repeat the Phase 4 pilot and inspect its 30 synthetic cases.
