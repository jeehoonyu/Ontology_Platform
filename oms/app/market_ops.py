"""Durable run history shared by scheduled collection and operator retries."""
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path

from .market_archive import COMPANIES, DAY, SCHEMA

# NYSE holiday calendar. Early closes still produce one daily bar.
HOLIDAYS = {
    2026: "0101 0119 0216 0403 0525 0619 0703 0907 1126 1225",
    2027: "0101 0118 0215 0326 0531 0618 0705 0906 1125 1224",
    2028: "0117 0221 0414 0529 0619 0704 0904 1123 1225",
}
EPOCH = date(1970, 1, 1)
TABLES = """
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY, started INTEGER, scheduled INTEGER, finished INTEGER,
 kind TEXT, state TEXT, backup TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS run_progress(
 run INTEGER PRIMARY KEY, stage TEXT NOT NULL, heartbeat INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS attempts(
 run INTEGER, symbol TEXT, attempt INTEGER, checked INTEGER, issues TEXT,
 latest INTEGER, prices INTEGER, news INTEGER, duplicates INTEGER,
 PRIMARY KEY(run,symbol,attempt));
CREATE INDEX IF NOT EXISTS attempts_symbol ON attempts(symbol,run,attempt);
CREATE TABLE IF NOT EXISTS forecasts(
 symbol TEXT, day INTEGER, created INTEGER, features TEXT, model TEXT,
 prediction TEXT, PRIMARY KEY(symbol,day));
CREATE TABLE IF NOT EXISTS outcomes(
 symbol TEXT, day INTEGER, settled INTEGER, direction INTEGER, PRIMARY KEY(symbol,day));
"""


def session(day, step=-1):
    while True:
        dt = EPOCH + timedelta(days=day)
        if dt.year not in HOLIDAYS:
            raise ValueError("Extend NYSE calendar")
        if dt.weekday() < 5 and dt.strftime("%m%d") not in HOLIDAYS[dt.year].split():
            return day
        day += step


def slot(now):
    # Scheduled times on the UTC-7 host.
    return max(day*DAY+minute*60 for day in (now//DAY-1, now//DAY)
               for minute in (15, 1410) if day*DAY+minute*60 <= now)


def path():
    return Path(os.environ["MARKET_DB"])


class Busy(Exception):
    pass


@contextmanager
def exclusive():
    # OS releases this independent SQLite lock even on process termination.
    with closing(sqlite3.connect(str(path())+".lock", timeout=0)) as guard:
        try:
            guard.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise Busy from exc
        with closing(sqlite3.connect(path())) as db:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA + TABLES)
            with db:
                db.execute("UPDATE runs SET state='interrupted',finished=? WHERE state='running'", (int(time.time()),))
            yield db


def start(db, symbols, kind):
    now = int(time.time())
    with db:
        run = db.execute("INSERT INTO runs(started,scheduled,kind,state) VALUES (?,?,?,'running')",
                         (now, slot(now) if kind == "scheduled" else None, kind)).lastrowid
        db.executemany("INSERT INTO attempts VALUES (?,?,0,?, 'pending',NULL,0,0,0)",
                       [(run, s, now) for s in symbols])
    return run


def record(db, run, symbol, attempt, snap, inserted):
    now = int(time.time())
    prices, news = inserted
    points = (snap.get("quote") or {}).get("points", [])
    valid = [int(t//DAY) for t,p in points if p > 0 and t//DAY < now//DAY]
    latest = max(valid, default=None)
    issues = []
    if not latest:
        issues.append("Yahoo prices")
    elif latest < session(now//DAY-1):
        saved = db.execute("SELECT max(day) FROM closes WHERE symbol=?", (symbol,)).fetchone()[0]
        if (saved or 0) < session(now//DAY-1):
            issues.append("stale close")
    for key, label in (("stories", "Yahoo news"), ("archive", "Google news")):
        if snap.get(key) is None:
            issues.append(label)
    items = (snap.get("stories") or []) + (snap.get("archive") or [])
    if not items:
        issues.append("empty news")
    if snap.get("finbert_unavailable") or not os.getenv("FINBERT_DIR"):
        issues.append("FinBERT")
    duplicates = len(valid)+sum(0 < s["published"] <= now for s in items)-prices-news
    with db:
        db.execute("UPDATE run_progress SET heartbeat=? WHERE run=?", (now, run))
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?)",
                   (run, symbol, attempt, now, ", ".join(issues), latest, prices, news, duplicates))
    return not issues


def current(db):
    return db.execute("""SELECT * FROM (
      SELECT *, row_number() OVER(PARTITION BY symbol ORDER BY run DESC,attempt DESC) AS rank
      FROM attempts) WHERE rank=1 ORDER BY symbol""").fetchall()


def health():
    now = int(time.time())
    if not os.getenv("MARKET_DB") or not path().is_file():
        return None
    with closing(sqlite3.connect(path().resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone():
            return None
        runs = [dict(r) for r in db.execute("""SELECT r.*, count(distinct symbol) AS symbols,
          sum(prices) AS prices,sum(news) AS news,sum(duplicates) AS duplicates,
          sum(attempt>1) AS retries FROM runs r JOIN attempts a ON a.run=r.id
          GROUP BY r.id ORDER BY r.id DESC LIMIT 10""")]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='run_progress'").fetchone():
            for run in runs:
                progress = db.execute("SELECT stage,heartbeat FROM run_progress WHERE run=?", (run["id"],)).fetchone()
                if progress:
                    run.update(dict(progress))
                    run["stalled"] = run["state"] == "running" and now-progress["heartbeat"] > 900
        due = slot(now-900)
        scheduled = db.execute("SELECT max(scheduled) FROM runs").fetchone()[0]
        last = db.execute("SELECT max(finished) FROM runs WHERE state='complete' AND kind='scheduled'").fetchone()[0]
        expected = session(now//DAY-1)
        saved = dict(db.execute("SELECT symbol,max(day) FROM closes GROUP BY symbol"))
        failures = []
        lagging = []
        for row in current(db):
            item = dict(row)
            item["saved"] = saved.get(item["symbol"])
            if not item["issues"] and (item["saved"] or 0) < expected:
                item["issues"] = "stale close"
            if item["latest"] and item["latest"] < expected:
                lagging.append(item["symbol"])
            if item["issues"]:
                failures.append(item)
        return dict(lagging=lagging, stale=sum(saved.get(s, 0) < expected for s in COMPANIES), runs=runs, failures=failures, last=last, expected=expected,
                    missed=not scheduled or scheduled < due,
                    forecasts=db.execute("SELECT count(*) FROM forecasts").fetchone()[0],
                    settled=db.execute("SELECT count(*) FROM outcomes").fetchone()[0])


def freeze(db, symbol, model):
    """Freeze a simple cold-start forecast before the session and append outcomes later."""
    now = int(time.time())
    today = now//DAY
    closes = dict(db.execute("SELECT day,price FROM closes WHERE symbol=? AND seen<=?", (symbol, now)))
    with db:
        for row in db.execute("""SELECT day FROM forecasts WHERE symbol=?
                AND NOT EXISTS (SELECT 1 FROM outcomes o WHERE o.symbol=forecasts.symbol AND o.day=forecasts.day)""", (symbol,)):
            day = row[0]
            end = session(day+1, 1)
            if end < today and day in closes and end in closes:
                diff = closes[end] - closes[day]
                db.execute("INSERT INTO outcomes VALUES (?,?,?,?)", (symbol, day, now, (diff>0)-(diff<0)))
        day = session(today+1, 1)
        prior = session(day-1)
        if prior != today or not model:
            return
        second = session(prior-1)
        third = session(second-1)
        if second not in closes or third not in closes:
            return
        rows = db.execute("""SELECT digest,score FROM news WHERE symbol=? AND model='FinBERT'
            AND published>=? AND seen<=? AND score IS NOT NULL ORDER BY digest""",
                          (symbol, prior*DAY, now)).fetchall()
        total = sum(row[1] for row in rows)
        if total:
            features = dict(scores=[tuple(r) for r in rows], closes={d:closes[d] for d in (second,third)})
            prediction = dict(sentiment=total>0, momentum=closes[second]>closes[third])
            db.execute("INSERT OR IGNORE INTO forecasts VALUES (?,?,?,?,?,?)",
                       (symbol, day, now, json.dumps(features), model, json.dumps(prediction)))
