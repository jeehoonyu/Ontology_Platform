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
