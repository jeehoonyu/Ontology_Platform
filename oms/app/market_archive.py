"""Local public-market research archive. Only the collector writes to it."""
import hashlib
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

DAY = 86400
FILINGS = {
    "AAPL": ("Apple Inc.", "320193/000032019325000079/aapl-20250927.htm"),
    "MSFT": ("Microsoft Corporation", "789019/000095017025100235/msft-20250630.htm"),
    "NVDA": ("NVIDIA Corporation", "1045810/000104581026000021/nvda-20260125.htm"),
    "AMZN": ("Amazon.com, Inc.", "1018724/000101872426000004/amzn-20251231.htm"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS listings(
 symbol TEXT PRIMARY KEY, issuer TEXT, cik TEXT, security TEXT, exchange TEXT,
 filing TEXT, verified INTEGER);
CREATE TABLE IF NOT EXISTS news(
 symbol TEXT, digest TEXT, published INTEGER, seen INTEGER, title TEXT, url TEXT,
 clause TEXT, score REAL, model TEXT, PRIMARY KEY(symbol,digest));
CREATE TABLE IF NOT EXISTS closes(
 symbol TEXT, day INTEGER, price REAL, seen INTEGER, PRIMARY KEY(symbol,day));
"""


def collect(snapshot):
    symbol = snapshot["symbol"]
    issuer, filing = FILINGS[symbol]
    now = int(time.time())
    path = Path(os.environ["MARKET_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT OR IGNORE INTO listings VALUES (?,?,?,?,?,?,?)",
                   (symbol, issuer, filing.split("/")[0], "Common stock", "Nasdaq",
                    "https://www.sec.gov/Archives/edgar/data/" + filing, now))
        for stamp, price in (snapshot.get("quote") or {}).get("points", []):
            if stamp // DAY < now // DAY and price > 0:
                db.execute("INSERT OR IGNORE INTO closes VALUES (?,?,?,?)",
                           (symbol, int(stamp // DAY), price, now))
        for story in (snapshot["stories"] or []) + (snapshot.get("archive") or []):
            if not 0 < story["published"] <= now:
                continue
            title = story.get("headline", story["title"])
            key = hashlib.sha256(" ".join(title.casefold().split()).encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO news VALUES (?,?,?,?,?,?,?,?,?)",
                       (symbol, key, int(story["published"]), now, title, story["url"],
                        story.get("clause"), story.get("company_score"), story.get("company_method")))


def walk(prices, stories, observed=False):
    """Fit signal orientation and majority baseline using only settled earlier outcomes."""
    samples = []
    for i in range(1, len(prices)-1):
        day, price, seen = prices[i]
        end, close, known = prices[i+1]
        scores = [s["score"] for s in stories if s["model"] == "FinBERT"
                  and (not observed or s["published"] >= prices[i-1][0]*DAY)
                  and s["score"] is not None and prices[i-1][0]*DAY <=
                  (s["seen"] if observed else s["published"]) < day*DAY]
        if not scores or not sum(scores) or price == close:
            continue
        samples.append((day, max((end+1)*DAY, known if observed else 0, seen if observed else 0),
                        sum(scores)>0, close>price))
    folds = []
    for day, _, positive, up in samples:
        train = [(signal, outcome) for _, ready, signal, outcome in samples if ready <= day*DAY]
        if len(train) < 5:
            continue
        direct = sum(a == b for a,b in train)*2 >= len(train)
        baseline = sum(b for _,b in train)*2 >= len(train)
        folds.append(dict(time=day*DAY, train=len(train), predicted=positive == direct,
                          actual=up, baseline=baseline))
    return dict(samples=len(samples), folds=folds,
                hits=sum(f["predicted"] == f["actual"] for f in folds),
                majority=sum(f["baseline"] == f["actual"] for f in folds))


def report(symbol):
    path = os.getenv("MARKET_DB")
    if not path or not Path(path).is_file():
        return None
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        listing = db.execute("SELECT * FROM listings WHERE symbol=?", (symbol,)).fetchone()
        if not listing:
            return None
        prices = db.execute("SELECT day,price,seen FROM closes WHERE symbol=? ORDER BY day", (symbol,)).fetchall()
        stories = db.execute("SELECT * FROM news WHERE symbol=? ORDER BY published DESC", (symbol,)).fetchall()
        return dict(listing=dict(listing), closes=len(prices), count=len(stories),
                    recent=[dict(s) for s in stories[:10]], backfill=walk(prices,stories),
                    observed=walk(prices,stories,True))
