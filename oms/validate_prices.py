"""Standalone price-only robustness check. Never writes the live ledger."""
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen

from train_forecasts import (COMPANIES, DAY, HORIZONS, NAMES, calendar, eligible,
                             features, fit, interval, iso, metrics, predict)


def download(symbol, period="1y"):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={period}&interval=1d"
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "OntologyPlatform/1.0 (market research)"}),
                         timeout=20) as response:
                chart = json.load(response)["chart"]["result"][0]
            if chart["meta"]["symbol"] != symbol:
                raise ValueError(symbol)
            closes = chart["indicators"]["quote"][0]["close"]
            return {t // DAY: p for t, p in zip(chart["timestamp"], closes, strict=True)
                    if p and p > 0 and math.isfinite(p)}
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def walk(prices, days, horizon, extra=None):
    rows, tests = [], []
    fitted_month = None
    for i in range(7, len(days) - horizon):
        day = days[i]
        month = iso(day)[:7]
        if month != fitted_month:
            train = [row for row in rows if row["exit"] < day]
            if eligible(train):
                models = fit(train)
                fitted_month = month
        batch = []
        for symbol, bars in prices.items():
            x = features(bars, days, i, [])
            if x is None or any(d not in bars for d in days[i:i+horizon+1]):
                continue
            end = days[i+horizon]
            if extra is not None:
                x.extend(extra[day, symbol])
            batch.append(dict(s=symbol, day=day, exit=end, x=x, r=bars[end]/bars[day]-1))
        if batch and fitted_month == month:
            predict(models, batch)
            tests.extend(batch)
        rows.extend(batch)
    if not tests:
        raise ValueError("Insufficient price history")
    scores = {NAMES[j]: metrics(tests, j) for j in (0, 1, 4, 5)}
    for j in (4, 5):
        scores[NAMES[j]]["accuracy_delta_vs_momentum_95"] = interval(tests, j, 1, horizon)
    return dict(first=iso(tests[0]["day"]), last=iso(tests[-1]["day"]),
                dates=len({r["day"] for r in tests}), models=scores)


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        prices = dict(zip(COMPANIES, pool.map(download, COMPANIES), strict=True))
    start = max((date(2026, 1, 1)-date(1970, 1, 1)).days, max(min(p) for p in prices.values()))
    end = min(int(time.time()//DAY)-1, min(max(p) for p in prices.values()))
    days = calendar(start, end)
    report = dict(source="Yahoo Finance chart 1y daily close", first=iso(days[0]),
                  last=iso(days[-1]), sessions=len(days), issuers=len(prices),
                  missing=sum(d not in bars for bars in prices.values() for d in days),
                  horizons={})
    print(report, flush=True)
    for h in HORIZONS:
        report["horizons"][h] = walk(prices, days, h)
        print(h, report["horizons"][h]["dates"], flush=True)
    output = Path(__file__).resolve().parents[1] / "docs" / "price-validation.json"
    output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")


if __name__ == "__main__":
    main()
