"""Retrospective factor study, isolated from the prospective ledger."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from validate_prices import COMPANIES, DAY, download
from app.market_ops import EPOCH, path


def parse(symbol, html):
    if f'/money/symbol/{symbol.lower()}"' not in html.lower():
        return {}
    table = html.partition("<table")[2].partition("</table>")[0]
    clean = lambda s: " ".join(re.sub("<[^>]+>", "", s).split())
    if "ACTUAL EPSESTIMATE" not in clean(table).upper().replace("EPS ", "EPS"):
        headline = clean(html.partition("<h1")[2].partition("</h1>")[0])
        match = re.search(r"quarterly EPS of ([-$0-9.]+) vs ([-$0-9.]+) estimated .*? on ([A-Za-z]+ [0-9]+, [0-9]{4})", headline)
        if not match:
            return {}
        actual, estimate = (float(c.replace("$","")) for c in match.groups()[:2])
        d = (datetime.strptime(match[3], "%B %d, %Y").date()-EPOCH).days
        return {d: (actual-estimate)/max(.1, abs(estimate))}
    events = {}
    for row in table.split("</tr>"):
        cells = [clean(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) != 7:
            continue
        try:
            d = (datetime.strptime(cells[1], "%m/%d/%Y").date()-EPOCH).days
            actual, estimate = (float(c.replace("$","").replace("\u2212","-")) for c in cells[3:5])
        except ValueError:
            continue
        events[d] = (actual-estimate)/max(.1, abs(estimate))
    return events


def earnings(symbol, period="history"):
    url = f"https://www.statmuse.com/money/ask/{symbol.lower()}-earnings-{period}"
    try:
        with urlopen(Request(url, headers={"User-Agent":"Mozilla/5.0"}), timeout=12) as response:
            return parse(symbol, response.read().decode())
    except OSError as error:
        print(symbol, error)
        return {}


def collect():
    with ThreadPoolExecutor(4) as pool:
        bars = dict(zip([*COMPANIES,"^TNX","^VIX"], pool.map(download,[*COMPANIES,"^TNX","^VIX"]), strict=True))
        events = dict(zip(COMPANIES, pool.map(earnings, COMPANIES), strict=True))
    print(len(bars),sum(bool(v) for v in events.values()))
    path().with_suffix(".inputs.json").write_text(json.dumps([bars,events]))


def factors(prices, events, days, yields, volatility):
    from collections import defaultdict
    result = {}
    for i in range(7, len(days)):
        cutoff, start = days[i-2], days[i-7]
        sectors = defaultdict(list)
        momentum = {}
        for symbol, bars in prices.items():
            if cutoff in bars and start in bars:
                momentum[symbol] = bars[cutoff]/bars[start]-1
                sectors[COMPANIES[symbol]["sector"]].append(symbol)
        for s, value in momentum.items():
            peers = [momentum[p] for p in sectors[COMPANIES[s]["sector"]] if p != s]
            relative = value-sum(peers)/len(peers) if peers else 0
            recent = max((d for d in events[s] if cutoff-90 <= d <= cutoff), default=None)
            surprise = events[s][recent] if recent else 0
            result[days[i],s] = [relative, int(bool(peers)), max(-1,min(1,surprise)),
                                 int(recent is not None), yields[cutoff], yields[cutoff]-yields[start],
                                 volatility[cutoff], volatility[cutoff]-volatility[start]]
    return result


def run():
    from validate_prices import walk, calendar, iso, HORIZONS
    bars, events = json.loads(path().with_suffix(".inputs.json").read_text())
    for group in (bars, events):
        for s in group:
            group[s] = {int(k): v for k,v in group[s].items()}
    yields, volatility = bars.pop("^TNX"), bars.pop("^VIX")
    start = max((datetime(2026,1,1).date()-EPOCH).days, max(min(p) for p in bars.values()))
    end = min(int(time.time()//DAY)-1, min(max(p) for p in bars.values()))
    days = calendar(start, end)
    extra = factors(bars, events, days, yields, volatility)
    report = dict(first=iso(days[0]), last=iso(days[-1]), sessions=len(days),
                  generated=time.time(), issuers=len(bars), horizons={},
                  missing=sum(d not in b for b in bars.values() for d in days),
                  epsIssuers=len({s for (d,s),x in extra.items() if x[3]}),
                  epsCoverage=sum(x[3] for x in extra.values())/len(extra))
    print(report, flush=True)
    for h in HORIZONS:
        base = walk(bars, days, h)
        study = walk(bars, days, h, extra)
        for name in ["Logistic regression", "LightGBM"]:
            study["models"][name+" (price only)"] = base["models"][name]
        report["horizons"][h] = study
        print(h,[(k,round(v["accuracy"]*100,2),round(v["net10"]*100,3)) for k,v in study["models"].items()],flush=True)
    output = Path(__file__).resolve().parents[1] / "frontend" / "src" / "workspaces" / "factor-validation.json"
    output.write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")


if __name__ == "__main__":
    collect()
    run()
