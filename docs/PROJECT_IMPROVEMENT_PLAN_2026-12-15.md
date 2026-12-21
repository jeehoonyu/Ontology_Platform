# Ontology Platform improvement plan

15 December 2026 · Baseline dev at 7645dfd · Proposed sequence

## Product goal

An analyst can see whether a company's data is current, trace a headline to a company and its competitors, compare forecasts using only information available at the time, and publish a reusable Workshop dashboard. A reviewer can reproduce every number and reject an unsupported relationship without changing the published view.

Use the existing 100-company universe for this work. Prioritize data quality and the analyst workflow before expanding coverage or training more models. The phases below are proposed release boundaries. The prospective evaluation runs in parallel as observations accumulate.

## Evidence and decisions

| Current evidence | Decision |
|---|---|
| The [comparison snapshot](market-comparison.json) contains 2,090 retrospective predictions for 97 issuers. Price-only got 1,026 right, FinBERT 1,023, combined 1,019 and majority 1,011. | Three extra correct calls separate the top two. Keep all models experimental. |
| The snapshot contains zero first-observed forecasts. MU, LOW and DE have no matched retrospective forecasts. | Explain exclusions per ticker and measure prospective coverage separately. |
| The [collector](../oms/collect_markets.py) runs under a signed-in Windows user. Its summary counts archived companies even when an individual refresh fails. | Separate stored history from current run health. |
| [Archive code](../oms/app/market_archive.py) has four filing-backed listings and five competitor pairs. Industry peers share a classification. | Preserve evidence types and expose their coverage. |
| [CI](../.github/workflows/ci.yml) executes scripts directly. test_market_archive.py and test_company_sentiment.py define unittest cases without invoking the runner. | Reproduce and close the silent test gap before relying on green checks. |

## Phase 1 — Make daily collection trustworthy

**Priority P0 · Backend and operations**

1. Run both skipped suites explicitly in CI. Assert nonzero case counts for each and use a temporary failing assertion to prove CI catches regressions. Keep the existing script suite working.
2. Persist run ID, scheduled time, start and end, source, symbol, fetch result, new rows, duplicates, retries, inference failures and latest usable trading date. Record failures even when no data arrives. Retain the last successful snapshot separately.
3. Add a Markets health panel with last success, expected sessions, missing sources, stale symbols and an authorized retry for selected failures. Account for weekends, exchange holidays and partial sessions. Make retries idempotent and protect against overlapping runs.
4. Add a missed-run alert, a backup and a restore drill. For unattended deployment, move the job to a managed worker after verifying equivalent UTC cutoffs. Disable the local schedule only after handoff.
5. Record source permissions and model-use restrictions before sharing data outside the local research environment.

**Release checks** — Simulate an outage, a missed run, duplicate responses and a restart. Every run accounts for all scheduled symbols. Failed refreshes remain visible beside saved data. Repeating a run preserves original observation times. Restore a fresh database and reconcile counts and checksums. Confirm the browser shows stale data accurately.

## Phase 2 — Connect Markets to the ontology

**Priority P1 · Data and graph**

1. Use stable IDs for issuers, securities, listings, stories, sectors and events. Store source URL, effective dates, first observation, revision, review status and reviewer on each relationship. Preserve prior versions for historical queries.
2. Reconcile listings against primary filings. Report verified, pending and conflicting counts out of 100. Prioritize ambiguous tickers and audit missed mentions for MU, LOW and DE. Treat missing coverage as unknown.
3. Add a review queue for proposed news links and competitors. Reuse the platform graph and permission system. Show peer and competitor edges separately, with source evidence and a date filter. Require explicit approval for promotion.
4. Pilot earnings releases and SEC filings for ten issuers. Capture publication, acceptance, ingestion and revision times. Keep raw evidence linked to derived features.

**Release checks** — Trace NVIDIA to AMD and PepsiCo to Coca-Cola, inspect the filing and return to the same chart state. A viewer cannot approve an edge. Rejecting or superseding a candidate preserves audit history. A replay before approval cannot see the later decision. Every verified edge has evidence.

## Phase 3 — Build the analyst workflow in Workshop

**Priority P1 · Frontend and platform**

1. Make the selected company, date range and time mode explicit across chart, news, graph and forecast panels. Label aggregate and per-company results separately. Preserve filters in shareable URLs.
2. Expose permission-checked market datasets to Workshop. Add a template with price, sentiment, coverage, competitor graph and forecast widgets. Allow independent bindings, linked selections and a clear reset.
3. Reuse the [Live Studio plan](GOAL_WORKSHOP_LIVE_STUDIO_2026-12-11.md) for resizing, movement between sections, keyboard and touch controls, undo and layout persistence. Keep draft, preview and published states distinct.
4. Paginate long histories, fetch details on demand and measure response times for a year of data. Keep saved history usable during provider outages.

**Release checks** — In six Playwright viewports, choose a company, investigate a signal, move and resize a widget, bind a second ticker, undo, reload, preview and publish. Confirm readers see only the published revision. Test denied access, save conflicts and failed feeds. Check keyboard navigation and mobile overflow. Record timings before and after.

## Phase 4 — Evaluate forecasts prospectively

**Priority P1 · Research and validation**

Start recording predictions in phase 1. Wait for enough settled observations before deciding whether to promote a model.

1. Persist each forecast before its outcome with the cutoff, feature snapshot, model hash, training dates and prediction. Append outcomes later. Keep retrospective search out of the first-observed cohort.
2. Freeze the evaluation protocol before testing. Compare majority, price momentum, FinBERT, combined, regularized logistic regression and LightGBM on identical eligible dates. Report price-only results on all available dates separately to reveal selection effects.
3. Evaluate 1, 5 and 20 trading sessions. Exclude unsettled or overlapping training labels at each cutoff. Adjust for splits, record missing sessions and use historical membership where available. Fit preprocessing and tune only on older data.
4. Report sample sizes, coverage, balanced accuracy, class recall, probability calibration where available and paired uncertainty intervals using blocks of dates. Break down by sector and month. Include costs and turnover for any simulated strategy.

**Decision rule** — Proposed minimum of 1,000 first-observed issuer forecasts across at least 60 distinct trading dates per horizon. These counts trigger review only. Require an improvement over the strongest preregistered baseline with a positive lower confidence bound on an untouched period, stable results across time and documented limitations. Otherwise keep the model experimental and publish the negative result.

## Delivery and first pull request

Reuse dev. Follow the [integration plan](PLATFORM_INTEGRATION_PLAN_2026-12-14.md) and [UI rules](UI_DELIVERY_PLAN_2026-12-14.md). Submit one dev-to-master pull request per validated phase. Attach test counts, browser evidence, migration and rollback instructions, and a snapshot of the relevant metrics. Require full CI before merging and verify master afterward.

**First working slice** — Fix the two silent test runners, persist one collection run with per-source outcomes, start immutable forecast recording and show a failed-source warning beside saved history. Demonstrate a failed refresh and successful retry without changing any original timestamps. This gives the team immediate operational evidence while prospective predictions accumulate.
