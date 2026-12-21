# Financial dashboard

Open Decision Intelligence → Markets at `/workspace/decision`. Enter an exchange ticker such as AAPL. The market view needs the existing view permission and outbound HTTPS access to query1.finance.yahoo.com and feeds.finance.yahoo.com. Only the symbol and fixed feed parameters go to the providers. Check provider licensing before redistribution.

The page polls once per minute while active. Yahoo Finance may delay quotes or block requests. Daily prices use the chart feed's close series, including the current session when present. Times display in the browser's local timezone. News and prices can fail separately.

## Connect newsent

Fetch `GET /financial/market?symbol=AAPL` with a platform session. Pass each story's item_id, target and title to your scoring pipeline. The ID is the SHA-256 digest of the whitespace-normalized, case-folded headline encoded in UTF-8. The response deduplicates identical headlines and shows at most 20.

Set the server environment variable `NEWSENT_SCORES_PATH` to a UTF-8 JSON Lines file containing one newsent Score per line. Use an absolute path visible to the backend. Replace the example item ID with the feed ID.

```json
{"item_id":"example","target":"AAPL","model":"example-v1","p_negative":0.1,"p_neutral":0.3,"p_positive":0.6}
```

The last valid matching record supplies positive probability minus negative probability. Use one scoring horizon and model version per file. Replace the file atomically. A cached result can persist for 60 seconds. Imported scores take priority over automatic scoring.

Unmatched headlines use the labeled word-count fallback. Headlines without recognized terms are unscored. The mean includes all scored headlines, including fallback scores. It describes this sample only. Live stories remain separate from reviewed historical evidence.

Run `python oms/test_financial_market.py` for the adapter checks. The browser suite uses deterministic feed responses so it can run offline.

## Optional automatic scoring

Use the [tested newsent revision](https://github.com/jeehoonyu/news-sentiment-model/tree/c983f709aec17638c9e20351cade903f20136651). Add its src directory to PYTHONPATH in the backend environment and install pandas, numpy and scikit-learn there. Set NEWSENT_TRAINING_CSV to an absolute path to a reviewed CSV with published_at, target, headline and label columns. Use UTC timestamps, uppercase ticker symbols, a consistent horizon and all three labels (-1, 0, 1). Keep licensed data outside Git.

On demand each worker fits the target-aware TF-IDF classifier and caches it until the file modification time changes. Allow for first-load latency. The dashboard reports inference status. Unknown targets, articles at or before the newest training timestamp and missing dependencies retain the fallback. This timestamp guard does not establish historical validity or predictive performance. The training file is shared by all users of the deployment.
## Financial PhraseBank research model

The [Financial PhraseBank](https://huggingface.co/datasets/takala/financial_phrasebank) corpus by Malo et al. is licensed [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/). Use this experiment for noncommercial research only. The repository includes metrics and training code. Keep the downloaded corpus and generated weights outside Git.

Use the newsent revision above and scikit-learn 1.10.0. Set NEWSENT_TONE_MODEL to a writable absolute JSON filename outside the repository. Run `python oms/train_market_tone.py`. Start the backend with that variable set to enable inference. Inference uses the exported JSON and Python standard library. Imported scores and eligible ticker models take precedence. Unset the variable and restart to disable the research model.

The training script verifies the source ZIP hash and reads the 50% agreement file. It groups sentences with identical normalized letter sequences to keep numeric variants together. It uses the first fold of a five-way stratified group split with seed 42. All rows share the generic target tone because this corpus lacks ticker labels. The classifier fits 3,877 rows and evaluates 969 unseen rows. The exported weights reproduce the original probabilities within numerical tolerance.

See [validation results](phrasebank.metrics.json). Confusion matrix rows are true classes and columns are predictions, both ordered negative, neutral, positive. Accuracy was 76.6% versus 59.4% for the training majority. Macro F1 was 73.0%. Positive recall was lowest at 65.4%. The split does not isolate issuers, all related stories or time periods. Live headline accuracy and investment performance remain unmeasured.

## Company sentiment and historical checks

In Decision Intelligence → Markets, expand Proposed ontology links under a matched headline. The API returns proposed story_issuer, issuer_security and security_listing edges with evidence and observation times. These are snapshot-local candidates based on Yahoo names and symbols. They are neither durable identifiers nor approved replay facts. They can be wrong for funds, ticker reuse, ambiguous names and multiple share classes.

The company score uses the first contrast clause mentioning the ticker or shortened quote name. Short tickers require a dollar sign when matched alone. A shared clause can still attribute another company's tone to the target. Unmatched stories have no company score. FinBERT runs locally when configured. Otherwise the app uses a supplied target score or scores the clause with the local PhraseBank export. The main News sentiment filter and average still describe the original feed.

For optional CPU inference install onnxruntime==1.32.0 and tokenizers==0.23.3 with NumPy. Download config.json, tokenizer.json and onnx/model_quantized.onnx from [the pinned conversion](https://huggingface.co/Xenova/finbert/tree/8f269abebfdd9009d7d9b5e96af7e5c6bfe50b20) into one directory, flattening the onnx subfolder. Set FINBERT_DIR to that directory before starting the API. The local tokenizer truncates at 128 tokens. To repeat [the comparison](finbert-comparison.json), run the training procedure above with FINBERT_DIR set and a fresh NEWSENT_TONE_MODEL output path. FinBERT achieved 87.72% accuracy and 86.88% macro F1 on the same 969 sentences. [FinBERT training](https://huggingface.co/ProsusAI/finbert) used PhraseBank, so overlap is possible. This does not establish out-of-sample superiority or company-specific accuracy.

Set MARKET_NEWS_HISTORY=1 to send the public ticker to Google News for up to 100 search results over 90 days. The optional search supplements Yahoo only for history. Exact case-folded headline duplicates are skipped after stripping Google publisher suffixes. Syndicated variants can remain. Feed outages and missing sessions reduce coverage.

Each session uses the mean positive-minus-negative probability or signed target score from the previous session's UTC date through midnight exclusive on the session date. The first point allows one preceding day. The return runs from that session's close to the next session's close. Current UTC day outcomes remain pending. Zero returns and zero scores are excluded from direction counts. Expand Historical validation to inspect dates and source links. The window changes with Price history. Search results are retrospective, selected today, and lack first-seen timestamps. No trading performance or point-in-time coverage is implied.

## Persistent archive and independent direction checks

Set MARKET_DB to an absolute writable SQLite file outside the checkout for the collector and the same path for the API. Configure FINBERT_DIR and the optional dependencies above. From oms run the following once per collection, preferably after US market close and again after UTC midnight.

    python collect_markets.py

Each invocation queries Yahoo and Google for 100 selected symbols, with three concurrent symbols and a single retry for missing news, missing prices or failed FinBERT inference. See the Windows schedule below. Repeated runs retain the first version per ticker and normalized title and the first completed close per UTC session date. Missing feeds may leave gaps. Keep a consistent FinBERT version per database. The archive is shared public market data visible to viewers through GET /financial/archive?symbol=NVDA. The dashboard shows the latest ten stored stories and full-history validation regardless of the live chart window.

For the original four issuers listing evidence comes from the linked SEC Form 10-K records in app/market_archive.py. Each row ties issuer CIK to common stock and a Nasdaq symbol as reported in that filing. Check for changes before extending coverage. News associations are candidates. Do not treat those as verified issuer statements.

The [December 15 snapshot](market-walk-forward.json) includes all chronological folds and source links. NVIDIA and Amazon were reserved before this run because Apple and Microsoft were inspected during development. The independent outcomes are Yahoo close directions, not human sentiment labels. FinBERT is frozen. For each issuer, aggregate matched scores from the preceding session date up to the new UTC session date. Exclude zero sums and unchanged returns. After five eligible prior outcomes, choose the sign orientation with better past accuracy (direct on ties). The baseline predicts the past majority direction (up on ties). Both wait until the UTC day after the outcome close. First-observed mode additionally waits for both price records to be collected and requires publication and observation inside the signal window.

The initial publication-time evaluation matched 3/7 for NVDA and 5/9 for AMZN versus 3/7 and 2/9 for the baseline. The sample is small, historical search is selective and price data can be revised. First-observed mode has no settled predictions yet. The two development symbols are excluded from the independent total. Raw news and weights stay local.

## Daily coverage and model comparison

The Windows task OntologyPlatform-Markets runs at 16:30 and 17:15 local time on this UTC−07:00 host. The first pass observes news before the UTC cutoff and the second stores completed closes after midnight UTC. The machine needs network access and a signed-in user. Missed starts are enabled. Review trigger times if changing time zones. The action follows the current checkout, so keep the scripts available on the deployed branch.

On a new Windows installation use Python with the backend requirements, NumPy, tokenizers and onnxruntime. Put the three model files under %LOCALAPPDATA%/OntologyPlatform/finbert. Optional Python packages installed into the sibling runtime directory take precedence. Run oms/install_market_task.ps1 once. The task writes history.sqlite, history.log and history.summary.json under %LOCALAPPDATA%/OntologyPlatform. Set MARKET_DB for the API to that SQLite path. Check Get-ScheduledTaskInfo -TaskName OntologyPlatform-Markets for the exit code. The collector returns nonzero for incomplete runs. To retry selected companies run python oms/daily_markets.py NVDA AMD.

The fixed [company list](../oms/app/companies.csv) uses the [S&P 500 constituents dataset](https://github.com/datasets/s-and-p-500-companies/blob/main/data/constituents.csv) for CIK, sector and sub-industry. It is a selected sample, with current classifications and survivorship bias. Same-industry peers are separate from five symmetric competitor pairs supported by [NVIDIA](https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm) and [PepsiCo](https://www.sec.gov/Archives/edgar/data/77476/000130817926000172/pep015012-ars.pdf#page=15). These are product-market relationships. The remaining listings have no SEC verification flag.

Open Company coverage and model comparison for aggregate results or Saved history for individual folds. The [December 15 comparison](market-comparison.json) counts matched issuer-session predictions. Each expanding window uses at least five settled outcomes for the same issuer. The price signal is the direction between sessions t−3 and t−2 (flat counts as nonpositive). FinBERT uses the sign of summed company scores. Each signal is inverted if past accuracy is below half. The combined classifier adds signed votes weighted by past correct minus incorrect counts before inversion. Ties use the training majority. The comparison uses only dates with usable sentiment and price history, so it does not measure all-day price-only performance. The earlier single-signal report has a broader date set.

Publication-time backfill produced 2,090 predictions across 97 issuers. MU, LOW and DE lacked enough eligible data. First-observed evaluation requires future collections. Backfilled forecasts share overlapping dates and news and do not establish a predictive advantage.

## Phase 1 operations

Open Markets → Collection health. GET /financial/health is viewer-readable. POST /financial/retry?symbol=NVDA requires execute permission, accepts only an outstanding symbol and uses the same nonblocking SQLite lock as the scheduled worker. Retries bypass the live dashboard cache. Each scheduled symbol has a pending row before network access. Every attempt records missing sources, latest returned session, new counts and duplicates. A failed attempt gets one automatic retry. A new writer marks abandoned runs interrupted. The next scheduled pass rechecks all symbols. A successful partial retry does not rewrite the last full run.

The panel polls every 30 seconds and flags a missing slot after 15 minutes. The fixed UTC slots are 23:30 and 00:15. Align them with the Windows triggers if changing host timezone. The [NYSE calendar](https://www.nyse.com/markets/hours-calendars) covers 2026–2028. Early closes count as sessions. Extend the calendar before expiry. The expected session advances after UTC midnight. When the provider returns old bars but the expected close is already stored, the panel shows a lagging feed separately. A missing price response still counts as a failure. Alerts are in-app only. A signed-in Windows session is still required.

Successful symbol refreshes append prospective raw FinBERT and lagged momentum directions for the next session when eligible, with a timestamp, input identifiers, scores, prices and ONNX checksum. Subsequent runs append settled directions. This pilot ledger is separate from the recomputed walk-forward benchmark. The latest forecast is never substituted for an earlier one.

### Backup and recovery

Scheduled and manual CLI runs make an online SQLite snapshot beside MARKET_DB under history.sqlite.backups, with integrity check, table counts and SHA-256 manifest. Keep the latest 30 snapshots. A browser retry is included in the next backup. Local backups share disk failure risk. Copy verified pairs to approved independent storage for disaster recovery. Keep raw headlines, user data, model files and backups out of Git.

From oms, with a new destination file, run:

    python app/market_backup.py <archive.sqlite>
    python app/market_backup.py <snapshot.sqlite> --restore-to <new.sqlite>

The second command checks the manifest and integrity before copying and reconciles row counts after restoration. It refuses an existing destination. Pause the scheduled task and collector before switching databases. Keep the original file. Point the API and worker at the same restored database, regenerate the summary with a collection and verify counts and first-seen timestamps before resuming. Windows daily_markets.py uses the fixed local history.sqlite path. Restore to a staging file first and preserve the original under a separate name during cutover.

Use these feeds and the locally supplied models for internal research. Yahoo provides news and quotes, Google News provides search results, and FinBERT and the optional PhraseBank artifact have separate terms. Redistribution and commercial rights have not been established. Require review before external sharing. The API uses the existing shared market archive. Do not place private tenant datasets in it.

## Phase 2 financial ontology

Open Decision Intelligence → Markets → Financial ontology. Selecting a node opens its evidence. Explore follows a related company without changing the Markets ticker, history window or filters. Back returns to the earlier graph. Drag, zoom and pan are local to the current graph layout. The relationship selector also works without a pointer. Change Preview per category to see more relationships.

The [filing catalog](../oms/app/market_filings.json) contains one SEC 8-K index, filing and Exhibit 99.1 per pilot issuer. AAPL, MSFT, NVDA, AMZN, AMD, INTC, KO, PEP, MU and LOW have quarterly revenue or sales in USD billions at the source precision. Acceptance is the filing index time in Eastern time. Publication is a date, represented at UTC midnight for ordering. Evidence links point to original documents. The catalog is manually curated. Scheduled collection syncs these records and new archived news, without polling EDGAR for later quarters.

The initial import reconciled 10 of 100 listings with no identifier conflicts. The remaining 90 await evidence. Sector membership and 92 peer pairs come from industry classifications. Five competitor pairs come from the previously linked Form 10-K and annual report evidence. Unreviewed news is excluded from the Evidence view. Candidate generation retained existing clause matches and checked explicit Micron, Lowe's and Deere names. On the initial snapshot this raised candidate counts from 10 to 117 for MU, 10 to 25 for LOW and 0 to 33 for DE. No historical scores were changed.

GET /financial/graph accepts symbol and optional at (Unix seconds UTC). Relationships become visible only after both their effective date and recorded revision. Replay starts at graph import, even for earlier news. The original article observation is separately available. Issuers use CIK, common securities use the pilot issuer and share class, filings use accession numbers, stories use the archive title digest. Restrict use to this common-stock universe. Ticker changes and multi-class securities need additional reconciliation.

GET requires view. POST /financial/graph/review requires approve. Select a peer, supply a supporting SEC EDGAR filing URL and propose competition. Reviewers must check the cited text. The application checks URL format only. Approval or rejection appends a revision and requires the current revision number. Reviews affect the shared public financial archive, separate from tenant projects. Local authentication grants administrator rights. Deploy with production authentication for role separation. To load existing news run the collector with MARKET_DB configured. Preserve the complete SQLite file for rollback, including revision history.

## Phase 3 financial Workshop

Open an existing or new Workshop draft and choose Add financial template. This appends two sections and six widgets, opens Live Studio and participates in draft autosave. Cancel discards unapplied Studio edits. Undo in the builder removes the insertion. The dotted heading moves a widget, the lower right grip resizes it, and the inspector provides keyboard controls for size, position and section transfer. Use Dashboard to drag between sections and resize sections.

Dashboard company changes all linked widgets. Widget company in Live Studio and the corresponding company selector in Dashboard pin an individual widget. Follow dashboard removes the pin. History window, timing and Through UTC apply across tickers. Click a chart point or choose Inspect through to set a shared UTC cutoff. Reset filters restores AAPL, 90 days, first observed and no cutoff, preserving author-defined pins. Share the reader URL after setting filters. It contains ticker, window, timing and through. These are view settings, separate from saved layout and company pins.

Preview saves the draft. Publish makes the saved revision available via Open published. A later draft does not change the reader's layout. The backing data remains live against the local archive and requires view permission. Graph review actions are hidden in Workshop. The graph loads on expansion and honors the cutoff as a knowledge snapshot, independent of retrospective news timing. It includes older relationships still effective at that instant. Coverage and matched forecasts are per company. Portfolio totals remain in Markets.

GET /financial/workshop reads the saved archive without contacting quote or RSS providers. Configure MARKET_DB and run the Phase 2 graph import first. The endpoint limits history to 365 calendar days and returns ten headlines per page. First observed mode filters closes by availability and news by observation time. Publication mode is retrospective. Earlier observed coverage may be sparse. Blank windows are expected when the archive has no observations.

Local benchmark on a synthetic year of 365 price and news rows, median of ten FastAPI TestClient requests per endpoint. The existing archive report took 61.2 ms and returned 66,230 bytes. The bounded Workshop query took 34.4 ms and returned 45,881 bytes. The endpoints return different fields. This measures local server processing and serialization, excluding browser rendering and network latency.

## Multi-horizon validation

Open Markets → Forecast validation for the separate Phase 4 benchmark. See [training, settlement and cost assumptions](FORECAST_PROTOCOL.md). Earlier Workshop and Markets comparisons retain their original single-session methodology.
