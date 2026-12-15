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

This is a one-shot job. No background schedule is installed. It queries Yahoo and Google for four symbols. Repeated runs retain the first version per ticker and normalized title and the first completed close per UTC session date. Missing feeds may leave gaps. Keep a consistent FinBERT version per database. The archive is shared public market data visible to viewers through GET /financial/archive?symbol=NVDA. The dashboard shows the latest ten stored stories and full-history validation regardless of the live chart window.

Listing evidence comes from the linked SEC Form 10-K records in app/market_archive.py. Each row ties issuer CIK to common stock and a Nasdaq symbol as reported in that filing. Check for changes before extending coverage. News associations are candidates. Do not treat those as verified issuer statements.

The [December 15 snapshot](market-walk-forward.json) includes all chronological folds and source links. NVIDIA and Amazon were reserved before this run because Apple and Microsoft were inspected during development. The independent outcomes are Yahoo close directions, not human sentiment labels. FinBERT is frozen. For each issuer, aggregate matched scores from the preceding session date up to the new UTC session date. Exclude zero sums and unchanged returns. After five eligible prior outcomes, choose the sign orientation with better past accuracy (direct on ties). The baseline predicts the past majority direction (up on ties). Both wait until the UTC day after the outcome close. First-observed mode additionally waits for both price records to be collected and requires publication and observation inside the signal window.

The initial publication-time evaluation matched 3/7 for NVDA and 5/9 for AMZN versus 3/7 and 2/9 for the baseline. The sample is small, historical search is selective and price data can be revised. First-observed mode has no settled predictions yet. The two development symbols are excluded from the independent total. Raw news and weights stay local.
