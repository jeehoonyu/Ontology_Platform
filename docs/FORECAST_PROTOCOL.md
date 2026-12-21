# Phase 4 evaluation protocol v1

Frozen before fitting on the December 2026 archive. Use the fixed 100-company sample. No historical membership file is available. Retrospective publication dates are subject to search and selection bias. The deployment ledger is separate and only includes scores actually observed in time.

- Pool issuers by date. At each session t predict whether close(t+h) exceeds close(t) for h in 1, 5, 20 exchange sessions. Flat is non-up. Require uninterrupted sessions. Features are 1- and 5-session momentum, trailing five-return volatility through t-2, prior-session news mean and log count. Require FinBERT news since the preceding session date and before UTC midnight. Compare price momentum separately across all eligible dates.
- Use expanding training windows ending strictly before t. Require five distinct training dates, 50 examples and both classes. Fit a standard scaler and L2 logistic regression (C=1) and CPU LightGBM (40 trees, seven leaves, learning rate 0.05, minimum 20 rows per leaf, seed 42). No tuning. Compare to training majority, positive momentum, positive sentiment and a two-vote combination with majority breaking ties. Threshold 0.5.
- Report direction metrics for every matched forecast. For simulated trades, start at the first eligible date per issuer and skip overlapping entries. Up buys one unit of notional at the entry close and exits at the horizon close. Otherwise hold cash. Charge 10 basis points per side on traded notional, including the exit at its changed value. Show average per eligible nonoverlapping opportunity including cash, with no compounding, leverage, dividends or interest.
- Compare paired accuracy against the most accurate of the four baselines on the same rows. Resample contiguous date blocks of at least five sessions or the horizon, 1000 times, seed 42. With fewer than two complete blocks withhold intervals. Descriptive only. No promotion until an untouched prospective evaluation reaches 1000 observations and 60 dates per horizon and passes the plan's stability checks.

## Running and interpreting the pilot

Install oms/requirements-forecast.txt with Python 3.12. From oms run python train_forecasts.py with MARKET_DB pointing to the populated archive. The Windows scheduled collector enables fitting when %LOCALAPPDATA%/OntologyPlatform/forecast-libs exists. Install the optional packages there with pip --target. For other hosts set MARKET_TRAIN=1 and MARKET_SCHEDULED=1 on the full collector. The API only reads the resulting aggregate report and requires view permission. Open Markets → Forecast validation. Cost changes recompute net returns from gross return and two-sided turnover, without retraining.

The local archive stores immutable phase4_signals and phase4_results separately from earlier directional signals. Each forecast captures training dates, feature vector, model hash and cutoff. The latest eligible model is trained on historical publication-time examples available at fitting. Live inputs use the previous session's publication window with observations available by the run cutoff. Only runs before 13:00 UTC on the target exchange date can insert predictions. A subsequent run settles them after the full horizon closes. The report does not count historical publication-time search as forward observations.

Keep forecast-models and the .actions.json sidecar with the archive when moving hosts. The existing SQLite backup covers the prediction ledger. It does not copy model files, reports or split data. Each model JSON contains scaler parameters, coefficients, tree definitions and majority vote. The collector requests split events alongside chart prices. Forecasting reconciles historical closes when the new series confirms the split ratio. Missing event coverage and multiple sequential splits beyond the chart lookback need independent review.

## Initial results

The [aggregate report](forecast-validation.json) covers 66 sessions from September 15 through December 16, 2026. No missing issuer-session closes were found. The separate one-year Yahoo chart check returned six split events, all before this window. The 20-session evaluation has just 14 distinct entry dates. Sector and month figures are descriptive and share common market shocks.

| Sessions | Matched forecasts | Nonoverlapping opportunities | Logistic accuracy | Logistic net | LightGBM accuracy | LightGBM net |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 2,924 | 2,924 | 48.26% | −0.26% | 49.86% | −0.21% |
| 5 | 2,480 | 711 | 50.73% | −0.56% | 50.89% | −0.55% |
| 20 | 825 | 97 | 43.64% | −1.28% | 38.06% | −1.22% |

Net figures use 10 basis points per side. The intervals at one and five sessions include zero. The 20-session interval is withheld. The first batch recorded 88 issuer forecasts per horizon, with no outcomes settled. No model meets the promotion criteria.

## Longer price-only robustness check

Run python validate_prices.py from oms with the forecast dependencies installed. The script downloads rolling one-year Yahoo Finance daily closes, starting no earlier than January 2026, and excludes the current UTC date. Repeating it later will change the sample. It writes only the [aggregate comparison](price-validation.json). The live ledger and original experiment remain separate.

The December 17 run covered 241 sessions from January 2 to December 16 for the same 100 current constituents with no missing closes. Both models use only the three price features with news inputs fixed at zero. Fit at first eligibility and refit monthly using only outcomes ending strictly before prediction. Apply the same cost and overlap rules as above. The intervals measure paired accuracy differences against momentum. Different windows and refitting schedules preclude inferring the value of news by comparing these two experiments.

| Horizon | Entry dates | Momentum net | Logistic net | LightGBM net |
|---|---:|---:|---:|---:|
| 1 | 227 | -0.077% | -0.160% | -0.142% |
| 5 | 219 | +0.077% | -0.123% | -0.189% |
| 20 | 189 | +0.745% | -0.258% | -0.222% |

Both models trailed momentum on accuracy and simulated net return at every horizon. Only the 20-session accuracy differences had block intervals wholly below zero. These are retrospective results subject to constituent selection bias and shared market exposure.

## Sector, EPS and macro comparison

Run python validate_factors.py in oms with MARKET_DB and the forecast dependencies configured. The script caches inputs in a local .inputs.json sidecar and regenerates the [browser snapshot](../frontend/src/workspaces/factor-validation.json). Rebuild the frontend to refresh Markets > Forecast validation > Factor comparison. This experiment leaves the scheduled news model and prospective ledger unchanged.

The expanded and price-only models share the same rows, monthly refit dates, parameters, purged outcomes and transaction cost rules described above. Both exclude news. As of session t-2 the expanded models add

- Five-session momentum minus the equal-weight mean of the other tracked companies in the same sector. A separate flag indicates peer availability.
- Latest reported EPS minus consensus divided by absolute consensus with a $0.10 denominator floor, clipped to [-1,1]. Use the report date, expire after 90 calendar days and flag missing observations separately.
- Level and five-session change of the 10-year Treasury yield and VIX from Yahoo Finance daily chart closes (^TNX and ^VIX).

StatMuse Money earnings histories (for example https://www.statmuse.com/money/ask/aapl-earnings-history) provided multi-quarter tables for 12 companies and dated single reports for 80. Eight had no usable report. Only 22.78% of candidate feature rows had a current surprise. These are retrospective estimates without vintage verification. Coverage can itself encode selection effects. The comparison measures the combined changes and does not isolate earnings impact.

January 2 through December 16, 2026 covered 241 sessions and 100 companies with no missing equity closes. Average simulated net per nonoverlapping opportunity including cash at 10 bps per side follows.

| Sessions | Forecasts | Logistic accuracy | Logistic net | LightGBM accuracy | LightGBM net | Momentum net |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 22,700 | 50.93% | -0.097% | 47.59% | -0.130% | -0.077% |
| 5 | 21,900 | 50.47% | +0.068% | 49.21% | -0.074% | +0.077% |
| 20 | 18,900 | 49.78% | +0.187% | 45.66% | +0.333% | +0.745% |

Both expanded models improved net returns over the price-only fits at all horizons. Momentum still led both. Reusing the earlier evaluation window makes these exploratory results. No model was promoted.

## Five-year portfolio experiment

Run python portfolio_study.py from oms with the forecast dependencies and MARKET_DB configured. The local .five.json cache stores Yahoo Finance five-year daily closes. The .eps.json cache merges dated StatMuse observations with previous local history. Quarterly lookups extend the multi-report cohort into 2022 and 2023. Source availability varies across runs. Rebuild the frontend to publish the aggregate snapshot in Markets > Forecast validation > Portfolio backtest.

The frozen sample covers 1,255 SPY sessions from December 20, 2021 to December 18, 2026. The same 100 current companies are used throughout, creating survivorship bias. EPS feature coverage was 11.46% in 2022, 12.85% in 2023, 12.80% in 2024, 12.84% in 2025 and 23.85% in 2026. Only 13 companies had extended quarterly histories. Missing observations have an explicit flag. Revised estimates and uneven coverage limit inference.

Trading begins February 1, 2023 after 280 warm-up sessions. At the first rebalance of each quarter, refit the expanded factor models on the most recent 252 entry dates whose labels ended strictly before that rebalance. Use only complete holding periods. Rank scores at or above 0.5, breaking ties alphabetically. Momentum ranks nonnegative one-session returns through t-2. Allocate 5% each to up to 20 names with at most four per sector at rebalance. Weights drift between rebalances. Hold residual cash at zero interest. Charge 0, 10 or 25 basis points on absolute traded value, including initial purchases and final liquidation. SPY buys once and sells at the same horizon-specific endpoint. All results exclude dividends, taxes, interest and market impact.

Daily marked equity determines peak-to-trough drawdown and annualized sample volatility (square root of 252). Charts show month-end wealth and final liquidation. Cumulative returns at 10 bps per side follow.

| Sessions | Final close | Logistic | LightGBM | Momentum | SPY |
|---|---|---:|---:|---:|---:|
| 1 | Dec 18, 2026 | -41.19% | -3.82% | -65.57% | 76.71% |
| 5 | Dec 14, 2026 | -0.54% | 5.67% | 23.31% | 69.43% |
| 20 | Nov 30, 2026 | 26.36% | 7.77% | 35.24% | 78.06% |

This is exploratory research. The live ledger and scheduled model remain unchanged.
