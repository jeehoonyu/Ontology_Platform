"""Bounded public market snapshots. No tenant data leaves the service."""
import asyncio
import hashlib
import json
import math
import os
import re
import time
from functools import lru_cache
from threading import Lock
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Query

from .company_sentiment import analyze
from .market_graph import router as graph_router
from .production_auth import require_permission

router = APIRouter(dependencies=[Depends(require_permission("view"))])
router.include_router(graph_router)
CACHE = {}
TRAIN_LOCK = Lock()


@lru_cache(maxsize=1)
def trained(path, modified):
    from newsent.model import TargetSentimentModel, load_training_csv
    frame = load_training_csv(path)
    if set(frame.label) != {-1, 0, 1} or frame.published_at.max().timestamp() > time.time():
        raise ValueError("Expected three classes and no future labels")
    return TargetSentimentModel().fit(frame), frame.published_at.max().timestamp(), set(frame.target)


def target_scores(raw, symbol):
    items = headlines(raw, symbol, scores(symbol))
    path = os.getenv("NEWSENT_TRAINING_CSV")
    pending = [item for item in items if not item["modeled"]]
    if not path or not pending:
        return items, "disabled" if not path else "idle"
    try:
        with TRAIN_LOCK:
            classifier, cutoff, targets = trained(path, Path(path).stat().st_mtime_ns)
        if symbol not in targets:
            return items, "unknown target"
        eligible = [item for item in pending if item["published"] > cutoff]
        if not eligible:
            return items, "no eligible stories"
        predictions = classifier.predict_proba([symbol] * len(eligible), [item["title"] for item in eligible])
        for item, row in zip(eligible, predictions.itertuples(), strict=True):
            item.update(score=float(row.p_positive - row.p_negative), method="newsent · automatic", modeled=True)
        return items, "ready"
    except Exception:
        # Keep the independent price feed and imported scores usable on model failure.
        return items, "unavailable"
POS = set("beat beats growth gains gain surges surge rises rise upgrade upgrades strong record rally profits jumps".split())
NEG = set("miss misses falls fall drops drop losses loss weak cuts downgrade downgrades lawsuit plunges slump declines".split())


def enrich(raw, symbol):
    items, status = target_scores(raw, symbol)
    path = os.getenv("NEWSENT_TONE_MODEL")
    pending = [item for item in items if not item["modeled"]]
    if not path or not pending:
        return items, status
    from .market_tone import load, predict
    try:
        file = Path(path)
        model = load(file, file.stat().st_mtime_ns)
        predictions = [predict(model, item["title"]) for item in pending]
        for item, probs in zip(pending, predictions):
            label = ("Negative", "Neutral", "Positive")[probs.index(max(probs))]
            item.update(score=probs[2]-probs[0], method="PhraseBank · sentence tone",
                        modeled=True, tone=label, probabilities=probs)
        return items, "sentence tone active"
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError):
        return items, "sentence model unavailable"


def scores(symbol):
    path = os.getenv("NEWSENT_SCORES_PATH")
    result = {}
    if path:
        try:
            with Path(path).open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    if row["target"] != symbol:
                        continue
                    probs = [float(row["p_" + k]) for k in ("negative", "neutral", "positive")]
                    if all(0 <= p <= 1 for p in probs) and abs(sum(probs)-1) < 0.0001:
                        result[row["item_id"]] = (probs[2]-probs[0], str(row["model"]))
        except (OSError, ValueError, KeyError, TypeError):
            return {}
    return result


def headlines(raw, symbol, model, limit=20):
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError()
    items = {}
    for node in ET.fromstring(raw).iter("item"):
        title = " ".join((node.findtext("title") or "").split())
        link = (node.findtext("link") or "").strip()
        if not title or urlsplit(link).scheme != "https" or not urlsplit(link).hostname:
            continue
        key = hashlib.sha256(title.casefold().encode()).hexdigest()
        try:
            published = parsedate_to_datetime(node.findtext("pubDate")).timestamp()
        except (TypeError, ValueError, OverflowError):
            continue
        words = re.findall("[a-z]+", title.lower())
        pos, neg = sum(w in POS for w in words), sum(w in NEG for w in words)
        score, method = model.get(key, ((pos-neg)/(pos+neg) if pos+neg else None, "Headline words"))
        items.setdefault(key, dict(item_id=key, target=symbol, title=title, url=link,
                                   published=published, score=score, method=method, modeled=key in model))
    return sorted(items.values(), key=lambda i: -i["published"])[:limit]


def prices(raw, symbol):
    data = json.loads(raw)["chart"]["result"][0]
    meta = data["meta"]
    if meta["symbol"].upper() != symbol:
        raise ValueError()
    closes = data["indicators"]["quote"][0]["close"]
    points = [(t, v) for t, v in zip(data["timestamp"], closes)
              if v is not None and math.isfinite(v)]
    return dict(name=meta.get("shortName", symbol), currency=meta["currency"],
                price=meta["regularMarketPrice"], asof=meta["regularMarketTime"], points=points)


async def fetch(client, url):
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        buf = bytearray()
        async for chunk in response.aiter_bytes():
            buf.extend(chunk)
            if len(buf) > 2000000:
                raise ValueError()
        return bytes(buf)


@router.get("/financial/market")
async def market(symbol: str = Query(pattern=r"^[A-Z][A-Z0-9.-]{0,11}$")):
    return await fetch_market(symbol)


async def fetch_market(symbol, collecting=False):
    now = time.time()
    cached = None if collecting else CACHE.get(symbol)
    if cached and now - cached["fetched"] < 60:
        return cached
    events = "&events=splits" if collecting else ""
    urls = [f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3mo&interval=1d{events}",
            f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"]
    if collecting or os.getenv("MARKET_NEWS_HISTORY") == "1":
        urls.append(f"https://news.google.com/rss/search?q={symbol}+stock+when:90d&hl=en-US&gl=US&ceid=US:en")
    async with httpx.AsyncClient(timeout=8, headers={"User-Agent": "OntologyPlatform/1.0 (market research)"}) as client:
        responses = await asyncio.gather(*(fetch(client, url) for url in urls), return_exceptions=True)
    result = dict(symbol=symbol, fetched=now, quote=None, stories=None)
    for key, raw in zip(("quote", "stories"), responses):
        if isinstance(raw, Exception):
            continue
        try:
            if key == "quote":
                result[key] = prices(raw, symbol)
                if collecting:
                    result["splits"] = json.loads(raw)["chart"]["result"][0].get("events", {}).get("splits", {})
            else:
                result[key], result["inference"] = await asyncio.to_thread(enrich, raw, symbol)
        except (ValueError, TypeError, IndexError, KeyError, ET.ParseError, AttributeError):
            continue
    if len(responses) > 2:
        result["archive"] = None
        if isinstance(responses[2], bytes):
            try:
                archive = headlines(responses[2], symbol, {}, limit=100)
                existing = {s["title"].casefold() for s in result["stories"] or []}
                result["archive"] = []
                for story in archive:
                    headline = story["title"].rsplit(" - ", 1)[0]
                    if headline.casefold() not in existing:
                        existing.add(headline.casefold())
                        story["headline"] = headline
                        result["archive"].append(story)
            except (ValueError, TypeError, OverflowError, ET.ParseError):
                pass
    await asyncio.to_thread(analyze, result)
    if not collecting and result["quote"] and result["stories"] is not None:
        if len(CACHE) >= 128:
            CACHE.pop(next(iter(CACHE)))
        CACHE[symbol] = result
    return result

@router.get("/financial/archive")
async def archive(symbol: str = Query(pattern=r"^[A-Z][A-Z0-9.-]{0,11}$")):
    from .market_archive import report
    return {"archive": await asyncio.to_thread(report, symbol)}

@router.get("/financial/coverage")
def coverage():
    from .market_archive import COMPANIES
    path = os.getenv("MARKET_DB")
    summary = None
    if path:
        file = Path(path).with_suffix(".summary.json")
        if file.is_file():
            summary = json.loads(file.read_text())
    return dict(universe=COMPANIES, summary=summary)


@router.get("/financial/health")
def collection_health():
    from .market_ops import health
    return {"health": health()}


@router.post("/financial/retry", dependencies=[Depends(require_permission("execute"))])
async def retry_collection(symbol: str):
    from fastapi import HTTPException
    from .market_archive import COMPANIES
    from .market_ops import Busy
    from collect_markets import main
    if symbol not in COMPANIES or not os.getenv("MARKET_DB"):
        raise HTTPException(400, "Unknown or unconfigured symbol")
    try:
        return {"complete": not await main([symbol], "retry", delay=1)}
    except (Busy, ValueError) as exc:
        raise HTTPException(409, "Run active or symbol already recovered") from exc


@router.get("/financial/workshop")
def workshop_data(symbol: str, days: int = Query(90, ge=1, le=365),
                  timing: str = Query("seen", pattern="^(seen|published)$"),
                  page: int = Query(0, ge=0, le=100000), end: int | None = Query(None, ge=0, le=4102444799)):
    """Bounded, read-only market data shared by the Studio and published dashboards."""
    from .market_graph import connect
    from .market_archive import COMPANIES, DAY, walk
    from contextlib import closing
    from fastapi import HTTPException
    if symbol not in COMPANIES:
        raise HTTPException(404, "Unknown company")
    cutoff = min(int(time.time()), end) if end is not None else int(time.time())
    start = cutoff // DAY - days + 1
    observed = timing == "seen"
    field = "seen" if observed else "published"
    with closing(connect()) as db:
        db.execute("BEGIN")
        prices = db.execute("""SELECT day,price,seen FROM closes WHERE symbol=? AND day>=?
            AND day<? AND (?=0 OR seen<=?) ORDER BY day""",
            (symbol,start,min(int(time.time())//DAY,cutoff//DAY+1),observed,cutoff)).fetchall()
        args = (symbol, start*DAY, cutoff)
        where = f"symbol=? AND {field} BETWEEN ? AND ?"
        rows = db.execute(f"""SELECT published,seen,score,model FROM news WHERE {where}
            ORDER BY {field}""", args).fetchall()
        stories = db.execute(f"""SELECT title,url,published,seen,score,model FROM news WHERE {where}
            ORDER BY {field} DESC,digest LIMIT 10 OFFSET ?""", (*args,page*10)).fetchall()
        daily = {}
        for row in rows:
            if row["score"] is not None:
                daily.setdefault(row[field]//DAY, []).append(row["score"])
        return dict(symbol=symbol, issuer=COMPANIES[symbol]["issuer"], cutoff=cutoff,
                    news=len(rows), stories=[dict(s) for s in stories],
                    prices=[[r["day"],r["price"]] for r in prices],
                    sentiment=[[d,sum(values)/len(values)] for d,values in daily.items()],
                    comparison=walk(prices, rows, observed)["comparison"])


@router.get("/financial/forecasts")
def forecasts():
    archive = os.getenv("MARKET_DB")
    report = Path(archive).with_suffix(".forecast.json") if archive else None
    if not report or not report.is_file():
        return {"report": None}
    return {"report": json.loads(report.read_text())}


@router.get("/financial/history-quality")
def history_quality():
    from fastapi import HTTPException
    archive = os.getenv("MARKET_DB")
    file = Path(archive).with_suffix(".quality.json") if archive else None
    if not file or not file.is_file():
        return {"report": None}
    try:
        report = json.loads(file.read_bytes())
        digest = report.pop("reportHash")
        raw = json.dumps(report, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Invalid report")
        return {"report": report}
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise HTTPException(503, "Historical report failed verification") from exc


def research_snapshot(version=None):
    from fastapi import HTTPException
    archive = os.getenv("MARKET_DB")
    if not archive:
        raise HTTPException(404,"No research snapshot")
    base = Path(archive)
    try:
        if version is None:
            version = json.loads(base.with_suffix(".relative.json").read_bytes())["reportHash"]
        if not re.fullmatch("[0-9a-f]{64}",version):
            raise ValueError
        folder = base.parent/"research-v1"/"objects"
        raw = (folder/version).read_bytes()
        report = json.loads(raw)
        if (hashlib.sha256(raw).hexdigest()!=version or not isinstance(report,dict)
                or not {"results","vectors","code","source","first","last"} <= report.keys()):
            raise ValueError
        return folder,dict(report,version=version)
    except FileNotFoundError as exc:
        raise HTTPException(404,"No research snapshot") from exc
    except (ValueError,TypeError,KeyError,OSError) as exc:
        raise HTTPException(503,"Invalid research snapshot") from exc


@router.get("/financial/research")
def research(version: str | None = None):
    return research_snapshot(version)[1]


@router.get("/financial/research/position")
def position(symbol: str, version: str, target: str, horizon: int, index: int = -1):
    from fastapi import HTTPException
    folder,report = research_snapshot(version)
    try:
        digest = report["results"][str(horizon)][target]["ledger"]
        raw = (folder/digest).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=digest:
            raise HTTPException(503,"Invalid research ledger")
        records = json.loads(raw)
        if index < -1:
            raise IndexError
        record = records[index]
        return dict(day=record["day"],cutoff=record["cutoff"],trainEnd=record["trainEnd"],
                    model=record["model"],state=record["state"],score=record["scores"][symbol],
                    weights={k:w.get(symbol,0) for k,w in record["weights"].items() if k!="SPY"},
                    count=len(records),symbol=symbol)
    except (IndexError,KeyError) as exc:
        raise HTTPException(404,"No matching holding period or issuer") from exc
    except (ValueError,OSError) as exc:
        raise HTTPException(503,"Research ledger unavailable") from exc
