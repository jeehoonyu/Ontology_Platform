"""Bounded public market snapshots. No tenant data leaves the service."""
import asyncio
import hashlib
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Query

from .production_auth import require_permission

router = APIRouter(dependencies=[Depends(require_permission("view"))])
CACHE = {}
POS = set("beat beats growth gains gain surges surge rises rise upgrade upgrades strong record rally profits jumps".split())
NEG = set("miss misses falls fall drops drop losses loss weak cuts downgrade downgrades lawsuit plunges slump declines".split())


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


def headlines(raw, symbol, model):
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
    return sorted(items.values(), key=lambda i: -i["published"])[:20]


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
    now = time.time()
    cached = CACHE.get(symbol)
    if cached and now - cached["fetched"] < 60:
        return cached
    urls = [f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3mo&interval=1d",
            f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"]
    async with httpx.AsyncClient(timeout=8, headers={"User-Agent": "OntologyPlatform/1.0 (market research)"}) as client:
        responses = await asyncio.gather(*(fetch(client, url) for url in urls), return_exceptions=True)
    result = dict(symbol=symbol, fetched=now, quote=None, stories=None)
    for key, raw in zip(("quote", "stories"), responses):
        if isinstance(raw, Exception):
            continue
        try:
            result[key] = prices(raw, symbol) if key == "quote" else headlines(raw, symbol, await asyncio.to_thread(scores, symbol))
        except (ValueError, TypeError, IndexError, KeyError, ET.ParseError, AttributeError):
            continue
    if result["quote"] and result["stories"] is not None:
        if len(CACHE) >= 128:
            CACHE.pop(next(iter(CACHE)))
        CACHE[symbol] = result
    return result
