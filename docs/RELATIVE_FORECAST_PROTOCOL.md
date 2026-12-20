# Phase 8 and 9 research protocol

Freeze before fitting. Use the Phase 6 fixed sample, adjusted wealth and the 960 common trading intervals beginning at index 300. If the archive ends earlier, round available intervals down to a multiple of 20. Use all companies with a second sector member for all three targets. Exclude PLD because it has no comparable peer. Use 1, 5 and 20 sessions and refit quarterly on the last 252 entry dates with completed labels strictly before prediction. Use unchanged Phase 4 model settings. No tuning or production promotion.

Classify positive absolute return, excess over SPY, and excess over the equal-weight other members of the same current sector. Inputs end at t-2. Compare a price control with sector momentum and with added market indicators. Classify regimes using trailing 20-session SPY direction and realized volatility above the training median. Keep models pooled. Exclude EPS and news until matched point-in-time coverage exists. Score every holding period and retain inputs, scores and model hashes locally.

Use the same start and end for every portfolio. Compare capped long/cash, scaled exposure at 15% annualized trailing market volatility, equal weight, SPY and capped momentum at 0, 10, 25 and 50 bps per traded side. Charge initial entry and final liquidation. Use zero cash interest and reinvested provider adjustments. Report net return and peak drawdown. These are exploratory tests on a previously inspected window.

## Execution record

Run python relative_study.py from oms with MARKET_DB and the optional training dependencies configured after the Phase 6 dataset build. The study reads the immutable Phase 6 objects and publishes a local .relative.json pointer and content-addressed report. Keep research-v1 with this file. The view-protected research and position endpoints expose the aggregate and one selected holding period. In Workshop use Add research widgets to save the report ID into both widgets. Ticker bindings follow the existing dashboard controls. Horizon, target and costs are interactive viewing controls. They reset when reopening the widget.

The available window was 940 intervals, March 2, 2023 to November 30, 2026. The 99-company study produced 93,060, 18,612 and 4,653 observations per variant for 1, 5 and 20 sessions. The target is a positive return, positive excess over SPY, or positive excess over other companies in the current sector. Price uses lagged momentum and volatility. Sector adds leave-one-out sector momentum. The last variant adds Treasury yield and VIX levels and changes. Regimes describe results after scoring. Model fits use pooled data in every regime. No historical news, EPS, inflation or employment series was included. Saved vector and score ledgers are for the final feature variant.

Cumulative net percentage returns at 10 bps per side for LightGBM with market indicators

| Horizon | Absolute | Market relative | Sector relative | Equal weight |
|---|---:|---:|---:|---:|
| 1 | -6.73 | -10.20 | -31.49 | 103.58 |
| 5 | 29.48 | 63.69 | 61.92 | 104.50 |
| 20 | 20.97 | 89.38 | 54.79 | 104.44 |

At 20 sessions market-relative logistic returned 94.84%, SPY 92.77%, momentum 47.02% and scaled LightGBM 79.87%. The equal-weight benchmark is uncapped. Adjusted closes proxy dividend reinvestment. Four source disagreements from Phase 6 remain unresolved. The displayed resampling intervals compare accuracy with momentum, not portfolio outperformance. Models were trained on past information within the fixed sample, which still introduces survivorship bias. No prospective evidence is claimed.

## Operations and remaining gates

From oms use python research_recovery.py snapshot SOURCE_SQLITE NEW_DIRECTORY, then python research_recovery.py recover BACKUP_DIRECTORY NEW_DIRECTORY. Use a protected destination outside the source tree. Pause independent research publishers during the copy. The tool takes the collector lock and checks the SQLite snapshot, file hashes and restored table counts. It includes local models and research objects but excludes credentials, dependencies, application artifact databases and external model weights. Preserve those separately. The drill verified 700 files and the restored report ee7bf9b2b0b49300134f81ed47c894e9ba6592540ac685461ed80e9a1dc04867. A local copy is insufficient disaster recovery.

Run python research_recovery.py readiness SOURCE_SQLITE to check aggregate ledger counts. The existing prospective model had 88 one-session outcomes from one date and zero other outcomes. These are not observations for the new research candidates. No challenger is eligible. Independent model-specific monitoring, additional risk attribution, execution stress tests, immutable graph snapshots for live Workshop views, managed worker handoff and independent approval remain open.
