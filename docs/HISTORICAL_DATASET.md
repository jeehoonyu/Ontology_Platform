# Phase 6 historical research dataset

## Release status

The verified EPS target was missed. No verified estimate vintages were available for this run. Of ten StatMuse pilot queries across sectors, nine returned a dated report without a pre-release consensus timestamp and PLD was unavailable. The two comparison paths below are exploratory. No changes to the daily ledger, scheduled training, or published Workshop revisions.

Snapshot e77b65cd5deee3c8b2714fe043c72374ee80c811f6637fb2c32315ecc36efe49 was built locally from the Phase 6 working tree on 7a4f332. The manifest records the base revision and individual source file fingerprints. A second evaluation reproduced the aggregate report byte for byte. Raw objects are machine-local. A Git checkout alone cannot replay this ID.

## Data and decision rules

- The pinned [XNYS calendar](../oms/xnys_sessions.txt) was generated with exchange_calendars 4.13.4 for December 20, 2021 through December 18, 2026. All 100 stocks, SPY, the 10-year yield and VIX have valid observations on all 1,255 dates. Extra provider dates are recorded separately. This is a frozen study, not a rolling market calendar.
- Store original provider responses, quote close, adjusted close, wealth rebased to one, and reported dividend and split events. Yahoo quote closes can already reflect splits. No second adjustment is applied. Wealth uses adjusted-close ratios as a total-return proxy. It does not reconstruct the original tape or independently audit each dividend.
- Compare every equity and SPY close against Stock Analysis. The 0.5% tolerance flagged CMCSA (1,013), DHR (447), FDX (1,114) and T (77). Each has a non-integer action ratio. The reason for vendor differences remains unconfirmed. Keep the primary series for the full diagnostic, exclude these names from the restricted study and inspect source adjustments before promotion.
- Each company has a CIK, dataset-local security key, current symbol, venue and currency. Historical aliases, membership intervals and delisting dates remain unknown. Never interpret null as continuous membership. Both studies have survivorship bias.
- Optional history.vintages.json beside history.sqlite is an array of EPS or macro releases. Each record needs kind (eps or macro), id (ticker or series), period, value, source, released, observed and optional corrected. EPS also needs basis, estimate and consensus. Use YYYYQn fiscal labels for EPS. Supply explicit timezone offsets for every timestamp. Preserve original rows and append revisions. The cutoff is the earliest primary retrieval time. Invalid or late rows receive rejection reasons. Replaying an earlier cutoff with as_of filters by release, correction and actual observation. Market yields and VIX are indicators, not macroeconomic releases. No verified economic release series was supplied.
- Coverage counts completed calendar quarters as a proxy denominator for each fixed issuer. Fiscal alignment still requires an authoritative event calendar. Daily EPS freshness uses the prior 90 calendar days through t-2. Neither report counts nor freshness establish verified availability.

## Results

Cumulative net returns in percent after 10 bps per side. See [portfolio rules](FORECAST_PROTOCOL.md). Training uses trailing 252 labeled dates, quarterly refits and a 280-session warm-up. Decisions begin February 1, 2023. The 1, 5 and 20 session portfolios end on December 18, December 14 and November 30, 2026 respectively.

| Universe | Horizon | Logistic | LightGBM | Momentum | SPY |
|---|---:|---:|---:|---:|---:|
| 100 without EPS | 1 | -46.51 | 7.82 | -62.69 | 85.87 |
| 100 without EPS | 5 | -6.79 | 43.80 | 31.94 | 77.64 |
| 100 without EPS | 20 | 39.56 | 4.99 | 46.39 | 86.68 |
| 13 with retrospective EPS | 1 | 12.77 | 11.10 | 10.56 | 85.87 |
| 13 without EPS | 1 | 8.90 | 13.63 | 10.56 | 85.87 |
| 13 with retrospective EPS | 5 | 11.40 | 20.31 | 34.44 | 77.64 |
| 13 without EPS | 5 | 8.04 | 25.85 | 34.44 | 77.64 |
| 13 with retrospective EPS | 20 | 6.02 | 10.89 | 32.16 | 86.68 |
| 13 without EPS | 20 | 15.20 | 8.67 | 32.16 | 86.68 |

The cohort selects issuers with at least 20 cached dated observations and no reconciliation flags. This uses hindsight. Eleven are technology stocks, plus AMZN and JPM. The 20% sector and 5% issuer caps leave at least 70% cash. Compare the two restricted variants only with each other. The results do not establish an EPS advantage.

## Operations

1. Use Python 3.12 and the forecast dependencies. Set MARKET_DB to the existing local archive. Ensure portfolio_study.py has previously produced the .eps.json sidecar. Keep all caches outside Git.
2. Run python historical_dataset.py from oms to acquire sources and evaluate. Use --cached to rebuild from the last local source indices. Use --replay followed by the full manifest ID for an offline evaluation. Preserve the research-v1 directory, input sidecars and runtime versions. A changed code fingerprint requires the corresponding source checkout. Rolling secondary feeds may lose early dates on later acquisitions.
3. The verified aggregate appears in Markets > Forecast validation > Historical data quality and matched studies. GET /financial/history-quality uses the existing view permission. A missing report displays an empty state. A checksum mismatch returns HTTP 503. Hashes detect accidental corruption, not a malicious writer.
4. Back up the .quality.json file before regenerating. Replace it with a prior verified copy to roll back. No database migration is needed. The SQLite backup does not include research objects.

## Source inventory and limits

| Source | Use | Access and retention decision |
|---|---|---|
| Yahoo Finance chart | Bars, corporate actions, TNX and VIX | Quota and redistribution rights unverified. Four concurrent requests maximum in this importer. Local research cache only. |
| Stock Analysis | Second-source close comparison | Quota and redistribution rights unverified. Three concurrent supplementary requests maximum. Keep raw responses local. |
| StatMuse Money | Historical EPS pilot and earlier dated observations | Timestamp coverage insufficient. Retention and redistribution rights unverified. Do not publish raw responses. |
| Yahoo and Google news | Existing archive only | Provider quotas and article rights unresolved. Excluded from Phase 6 studies. |
| [SEC developer resources](https://www.sec.gov/about/developer-resources) | Existing filing references | Follow fair-access guidance and check exhibit rights separately. No new filing downloads. |
| [FRED vintage dates](https://fred.stlouisfed.org/docs/api/fred/series_vintagedates.html) | Candidate release vintages | Requires configured access and series-specific permissions. No new subscription. |
| Local FinBERT weights | Existing news pipeline only | Exact checkpoint license and redistribution review remain open. Excluded here. |

Concurrency settings are implementation choices. Provider quotas, storage terms and external distribution require confirmation before deployment. Next data dependency is a point-in-time consensus feed plus historical security master.
