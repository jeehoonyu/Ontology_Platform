# Phase 7 financial evidence review

In Markets open Financial ontology. Suggestions shows draft links from the ten-issuer filing catalog and explicit competition clauses in archived news. Review queue includes news mentions. Exceptions includes stale pending items older than 90 days, conflicting listings and unmatched sources. Forecasts shows the actual recorded model inputs. This model has no EPS dependency. Never imply causation by attaching the closest filing to its prediction.

The collector synchronizes the graph on its next run. To import without network calls from oms with MARKET_DB configured, use the following Python.

~~~python
from app import market_graph
from app.market_ops import exclusive
with exclusive() as db:
    market_graph.sync(db, list(market_graph.PILOT))
~~~

Review the source, enter a reason and confirm inspection before approval. Rejection requires a reason. Manual proposals need a second reviewer. A mismatch blocks approval. Archive match compares the normalized headline digest, title, publication time and URL. SEC catalog match checks local issuer and document references. Neither establishes the truth of the claim. SEC returned HTTP 403 for direct exhibit requests in this environment. External sources are opened by the reviewer. No arbitrary server-side URL fetch is performed.

Revisions append without changing prior decisions. Replay uses the as-of cutoff and disables review. A stale submission returns 409. Layout saves are local to browser, symbol and date. Workshop uses read-only graphs. Dated views replay as of the end of that UTC date. Undated Workshop graphs remain live and are not immutable dataset snapshots.

Pilot findings on the local archive

- The first comparison rule generated five investment comparisons. None explicitly asserted commercial rivalry. Removed versus-only matches.
- The revised rule produced one new Apple and Meta candidate with explicit rivalry language. One of one matched the wording in manual inspection. This is an in-sample language check, insufficient to estimate factual precision or widen the pilot.
- Ten SEC exhibit suggestions came from existing curated metadata, not fresh filing extraction. No real approvals were submitted. Browser approval and reversal used a disposable SQLite copy and the same ID at revisions 1, 2 and 3.

The change adds an index on news digest. Existing revisions remain readable. Roll back by reverting application code and retain the archive. Do not roll back the database over later review decisions.
