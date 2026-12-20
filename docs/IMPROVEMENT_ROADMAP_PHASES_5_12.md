# Ontology Platform improvement roadmap · Phases 5–12

Planning baseline · dev at 37c0c1b · 19 December 2026 · Proposed work

## Outcome

An analyst can open a company, check data freshness, trace a forecast to the facts available on its decision date, compare a constrained portfolio with alternatives, and publish a dashboard that a reviewer can reproduce. A failed collection, late filing or rejected relationship must be visible without corrupting the published view.

Continue the [first four phases](PROJECT_IMPROVEMENT_PLAN_2026-12-15.md), [integration plan](PLATFORM_INTEGRATION_PLAN_2026-12-14.md) and [UI delivery rules](UI_DELIVERY_PLAN_2026-12-14.md). Keep the existing 100-company sample until the quality gates pass. Preserve the live ledger. This roadmap authorizes no trading, external distribution or production model replacement.

## What the baseline tells us

| Observation | Implication |
|---|---|
| The latest successful dev workflow found was [49990521195](https://github.com/jeehoonyu/Ontology_Platform/actions/runs/49990521195), on 3e1d0a6. Three later commits are outside that run. | Establish CI evidence for the current revision. |
| The [workflow](../.github/workflows/ci.yml) executes test scripts directly. The price, factor and portfolio suites each exited 0 with no test output. Explicit unittest execution ran six tests. | Fix discovery and enforce nonzero counts before trusting the next green build. |
| Local run records 7–9 were interrupted and 10 was running about 109 minutes after starting. The collector logged completion of 100 symbols for the latest run. | Investigate finalization, backup and process exit. The log alone cannot establish success or data loss. |
| Local ledger snapshot showed 180 signals across two dates per horizon. Only 88 one-session outcomes on one date had settled. | Record continuously. Keep all comparisons exploratory until independent outcomes mature. |
| [Five-year study](FORECAST_PROTOCOL.md) used 1,255 sessions. Trading started February 2023. Only 13 companies had extended EPS histories. Coverage ranged from 11.46% in 2022 to 23.85% in 2026. | Improve event provenance and missing-data treatment before interpreting EPS effects. |
| At 10 bps per side, 20-session cumulative returns were 26.36% logistic, 7.77% LightGBM, 35.24% momentum and 78.06% SPY. Daily logistic lost 41.19%. Horizons ended on different dates. | Compare on common windows, attribute turnover and exposure, and keep negative results visible. |
| The last Markets rerun passed 66 browser cases. Graph focus was intermittent on the first pass. Research snapshots are bundled with the frontend. | Stabilize keyboard interaction and decouple publishing a report from rebuilding the UI. |

## Delivery order

Effort ranges are planning estimates for one engineer in focused engineering days. Provider approval, CI queues and prospective observation time are additional. Gates below are proposed targets unless inherited from the earlier protocol.

| Phase | Priority | Lead | Effort | Depends on |
|---|---|---|---:|---|
| 5. Reliable collection and test execution | P0 | Backend / CI | 3–5 | Current baseline |
| 6. Historical data and reproducibility | P0 | Data engineering | 8–12 | 5 |
| 7. Evidence-backed ontology | P1 | Ontology / review | 5–8 | 6 event schema |
| 8. Forecast design and market regimes | P1 | Research | 7–10 | 6 frozen sample |
| 9. Portfolio risk and attribution | P1 | Research / risk | 6–9 | 8 predictions |
| 10. Markets and Workshop experience | P1 | Frontend | 7–10 | 7 and 9 contracts |
| 11. Deployment, access and recovery | P1 | Platform | 4–7 | 5–10 |
| 12. Independent review | Release gate | Reviewer | 2–4 plus observation | 8–11 |

Plan for 42–65 engineering days sequentially. Start collecting immutable observations immediately. A new model version starts its own evaluation clock. Keep the existing version recording while a challenger runs in shadow.

## Phase 5 · Make operational evidence trustworthy

1. In [CI](../.github/workflows/ci.yml), distinguish direct assertion scripts from unittest modules. Run each suite once. Detect new TestCase modules automatically and fail on zero tests, import errors, or unexpected skips. Preserve direct-script audits. Print a manifest of file, runner, executed, failed and skipped counts.
2. Trace [collection](../oms/collect_markets.py) from scheduled launch through symbol writes, training, transaction commit, backup verification and exit. Include run ID, DB identity, stage start/end, elapsed time and exit code. Distinguish symbol processing complete from whole-run success.
3. Reproduce the inconsistent states against an isolated copy. Check task timeout, worker exit, lock ownership, backup errors and database path. Record evidence before choosing a fix. Use a heartbeat and reconcile abandoned jobs under the exclusive lock. Never rewrite unresolved history as successful.
4. Simulate termination after each stage, concurrent retry, malformed input, disk failure and one stale issuer. Retry incomplete symbols only. Verify immutable timestamps and unique signals. Surface the last good snapshot and failed stage in Markets.
5. Reproduce graph focus loss at desktop width. Wait for node readiness, restore focus after undo and verify keyboard movement. Retain the original assertions and save traces on failure.

**Exit** — All six previously silent cases execute. A temporary failing assertion in each suite fails the runner. Two consecutive scheduled cycles have matching logs, database state and verified backup. Forced interruption recovers without duplicate signals. Graph keyboard test passes 20 consecutive attempts at the affected width. Full CI passes on the proposed revision.

## Phase 6 · Build a reproducible historical dataset

- Inventory licenses, quotas, retention and redistribution rights for prices, earnings, rates, news, filings and model weights. Trial a historical consensus provider on ten companies across sectors before committing to a subscription. Keep restricted raw data out of Git.
- Store stable issuer and security IDs, exchange calendar, symbol history, membership intervals, delistings, splits, dividends and currency. Retain raw closes and separate adjusted and total-return series. Reconcile against a second source on a sampled set of dates and all flagged outliers.
- Version EPS by fiscal period, accounting basis, consensus snapshot time, release time, observation time, correction time and source. Reject post-release consensus. Preserve original and restated values. Store macro vintages and timestamps. Separate market indicators such as VIX from economic releases such as inflation and employment.
- Use as-of joins with explicit UTC cutoffs. Quarantine ambiguous dates. For prospective replay require actual observation by cutoff. Preserve missing indicators and a reason for every excluded row. Never forward-fill from future observations.
- Publish a versioned dataset manifest with input hashes, transformations, calendar, universe, code revision, schema and coverage by year, issuer and sector. Track eligible issuer-quarters separately from the share of daily feature rows with fresh EPS.

**Exit** — Every included event has traceable time and source. No future-value changes alter earlier features in perturbation tests. Every expected session is present or explained. Target at least 80% verified issuer-quarter coverage in each full year before generalizing EPS findings. If access falls short, ship a restricted-cohort study and a full-universe model without EPS. Keep fixed-universe results labeled until historical membership is available.

## Phase 7 · Connect financial evidence to the ontology

- Add or reconcile Company, Security, Sector, Filing, EarningsRelease, Estimate, MacroRelease, NewsItem, ForecastRun, Portfolio and Position. Reuse existing types and migrations. Link each computed value to its source revision.
- Separate verified competitors from industry peers and algorithmic candidates. Attach source excerpt or locator, evidence date, effective interval, reviewer, rejection reason and superseding revision. Never auto-approve inferred relationships.
- Build a review queue with duplicate detection, conflicting claims, stale evidence and reversible decisions. Add an as-of date, filters, saved graph positions and a keyboard-accessible list view.
- Pilot automatic suggestions from filings and news on ten companies. Measure precision on a manually reviewed sample before widening extraction. Keep generated drafts isolated from published ontology revisions.

**Exit** — A reviewer can trace a forecast to an EPS estimate, release and filing, reject a proposed rival, replay a prior date and verify an existing publication remains unchanged. All displayed verified edges carry evidence. Test unauthorized review and conflicting edits.

## Phase 8 · Test better prediction targets

1. Freeze a research protocol before fitting. Retain absolute direction as a control. Define market-relative return as security total return minus SPY total return over the same interval. Test sector-relative return against a point-in-time, leave-one-out peer basket separately.
2. Compare regularized logistic regression and LightGBM with majority, price momentum, equal weight and existing factor models. Use 1, 5 and 20 trading sessions. Evaluate price, sector, EPS, macro and timestamped sentiment additions one at a time on matched rows.
3. Start with interpretable trend and volatility regimes using trailing index returns and volatility calculated at the decision cutoff. Estimate thresholds on training data only. Report sample size and performance per regime. Use a pooled fallback for sparse groups.
4. Fit preprocessing, feature selection, calibration and tuning inside rolling training folds. Purge labels ending at or after the decision cutoff. Test an embargo for overlapping windows. Freeze candidate, benchmark, cost assumptions and primary endpoint before shadow scoring.
5. Save model artifact, seed, feature vector, training interval, input manifest and inference timestamp. Track balanced accuracy, Brier score, calibration, rank correlation, forecast coverage and paired date-block confidence intervals. Report all attempted variants.

**Exit** — Reproduce predictions from a manifest, pass leakage and missingness tests, and publish matched results with uncertainty. The already inspected 2021–2026 window remains exploratory. No claim of independent validation from splitting it again.

## Phase 9 · Evaluate portfolio construction and risk

- Compare SPY, equal-weight universe, capped momentum, current long/cash strategy and a volatility-scaled challenger. Use shared end dates and the same investable universe. Separate benchmark exposure from stock selection and cash drag.
- Keep long-only, no leverage, at most 20 positions, 5% per issuer and 20% per sector at rebalance as the initial policy. Test turnover limits, minimum trade sizes and rebalance buffers individually. Report drift, rejected orders and residual cash.
- Reconcile daily holdings, cash, dividends, fees and corporate actions. Model entry, rebalance and liquidation at 0, 10, 25 and 50 bps per side. Add spread and liquidity scenarios separately. Compare same-close assumptions with delayed execution using only executable signals.
- Show annualized return, volatility, maximum drawdown and recovery time, turnover, exposure, tracking error, benchmark-relative performance and return attribution by sector and period. Show the cash-rate assumption. Test abrupt gaps, missing quotes, delisting, split, flat prices and halted trading.

**Exit** — A deterministic small portfolio reconciles to hand calculations within one cent. No position violates rebalance constraints. Every equity change is explained. Display gross-to-net reconciliation and common-window benchmark results even when a candidate loses.

## Phase 10 · Make the analyst workflow usable

1. Replace bundled research JSON with permission-checked, versioned report endpoints. Keep the current snapshot as a labeled fallback. Include data as-of time, model version, exclusions, assumptions and stale status. Publish atomically after validation.
2. In Markets, place data health, benchmark comparison, net return and maximum drawdown above diagnostics. Link a selected date or drawdown to contributing issuers, graph evidence and source records. Provide a keyboard-accessible table equivalent for every chart.
3. In Workshop, add equity curve, risk, holdings, earnings calendar, factor attribution and data health widgets. Support drag across sections, drop previews, snapping, resizing, undo, keyboard moves and narrow-screen stacking. Explicitly show inherited versus independent ticker, horizon, date and run bindings.
4. Save layouts per user. Publish an immutable dashboard revision pinned to the ontology, dataset and report versions. Provide a separately labeled live mode, preview, revision diff and rollback. Recheck permissions on share and export.

**Exit** — In Chrome at 375, 768, 1024, 1280, 1366 and 1600 pixels, build a dashboard, bind two different tickers, drag and resize, save, refresh, publish, change the draft and reopen the original. Verify keyboard operation, no clipping, stale and empty states, API failures and access denial. Run one end-to-end path against seeded real endpoints in addition to mocked failure cases.

## Phase 11 · Operate and recover safely

- Move scheduling to a monitored worker only after matching local cutoff behavior. Run a read-only shadow comparison for five sessions, then switch a single writer. Retain a documented rollback to the previous scheduler.
- Back up SQLite, split and EPS caches, source manifests, model artifacts, report versions and configuration references. Keep secrets in managed storage. Verify checksums and restore into an isolated environment. Set initial recovery targets of one collection cycle of data loss and four hours to restore.
- Enforce viewer, editor, reviewer and operator permissions server-side. Audit retries, imports, review actions, publication, exports and rollback. Test cross-workspace isolation and revoked access.
- Measure API and rendering latency with fixed fixtures and hardware. Initial targets are p95 under 1 second for cached report reads and under 3 seconds to usable dashboard on the reference desktop. Record mobile results separately. Evaluate storage migration only if measured contention or query cost warrants it.

**Exit** — Restore a selected published dashboard and reproduce its totals from backup, demonstrate a failed deployment rollback, and verify missed-run and stale-data alerts reach the designated operator in a test environment.

## Phase 12 · Decide whether a challenger is useful

Before collecting challenger outcomes, register the primary horizon, benchmark, cost and risk limits. Proposed primary study is 20-session net excess return versus capped momentum at 10 bps per side, with SPY reported alongside. Keep 1 and 5 sessions secondary.

- Require at least 1,000 settled first-observed issuer forecasts on 60 distinct dates per horizon for review. These counts alone cannot establish portfolio performance. Require at least 12 nonoverlapping holding periods for the primary portfolio and extend observation if uncertainty remains high.
- Compare paired portfolio returns using time blocks that respect overlap. Require a positive lower 95% bound for the primary net improvement, stability across subperiods, acceptable drawdown under the preregistered limit and a documented 25 bps sensitivity check. Review missingness, concentration, calibration and model drift.
- If evidence is inconclusive, retain the benchmark and publish the negative or uncertain result. If evidence passes, require independent review before enabling a research default. Any change to the model or target creates a new version and a new prospective evaluation.

## First implementation checklist

- [ ] Reproduce the six-test gap with the current workflow and capture before/after runner output.
- [ ] Add automated suite detection, zero-count failure and a regression fixture.
- [ ] Snapshot run metadata and compare scheduler exit codes, backup timestamps and DB identity for runs 7–10.
- [ ] Reproduce interrupted finalization on a temporary archive, repair the confirmed cause and add fault-injection tests.
- [ ] Verify two scheduled cycles and the graph focus regression. Run browser checks and dispatch full dev CI.
- [ ] Attach evidence, migration and rollback notes to the Phase 5 review.

## Release discipline

Reuse dev. Keep one dev-to-master pull request per validated phase. Verify checks against the exact proposed commit and verify master after merge. Keep schema changes additive until restoration is proven. Preserve historical reports and allow rollback by selecting the preceding immutable revision. No release should depend on an untracked local input without a manifest and recovery procedure.

Track weekly progress in one table with phase, owner, commit, test counts, latest successful collection, missing data, settled dates, benchmark comparison, blocker and next decision. Defer adding more companies, large neural models and automated execution until the relevant evidence and operational gates pass.

## Phase 5 implementation record

The scheduled collector imported a function named run over its integer run ID. With training enabled this reproduced a SQLite binding error on the final update. The old completion log preceded that write. The last task exit was 1 and the last prior backup was December 16. Historical interrupted rows remain unresolved. A new writer reconciles abandoned runs under the archive lock without declaring them successful.

The collector now separates run identity from training, checkpoints each stage and symbol progress, and records terminal status after backup. A backup captures the committed data before its own completion receipt, so its restored run may still read running until reconciliation. A 15-minute stale heartbeat warns operators. Check the worker, archive path and stage before restarting. Do not bypass the exclusive lock. Automatic symbol retries target failures once. A subsequent normal run recovers abandoned work.

Local verification used a verified backup restored to a temporary archive. Two consecutive full 100-company scheduled-mode invocations with training enabled completed with exit 0. Both output backups restored with 6,800 closes, 540 signals and 88 outcomes. These were controlled runs, not two elapsed Windows scheduler slots. Verify the next two natural slots separately. The task schedule and existing live records were left intact.

The runner detected all six previously silent tests. Temporary failure probes, empty suites, unexpected skips and import errors failed as expected. Eight operations tests and two runner tests passed. The frontend built, 66 Markets browser checks passed across six widths and 20 consecutive 1280-pixel graph focus checks passed.

Deployment adds run_progress automatically on the next writer start. Read-only health supports older archives. Roll back UI and runner changes by reverting the release. If reverting the collector, disable scheduled training first to avoid the old binding failure. Preserve the additive table and backup files. Require full CI and real scheduler verification before release.
