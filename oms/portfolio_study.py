"""Offline five-year portfolio study. No live orders or ledger writes."""
import json
import statistics
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.market_ops import path
from train_forecasts import COMPANIES, DAY, HORIZONS, features, fit, iso, predict
from validate_factors import earnings, factors
from validate_prices import download


def cache(suffix):
    return path().with_suffix(suffix)


def refresh():
    symbols = [*COMPANIES, "^TNX", "^VIX", "SPY"]
    with ThreadPoolExecutor(3) as pool:
        bars = dict(zip(symbols, pool.map(lambda s: download(s, "5y"), symbols)))
        events = dict(zip(COMPANIES, pool.map(earnings, COMPANIES)))
    cache(".five.json").write_text(json.dumps(bars))
    merge(events)


def merge(events):
    history = {s: {} for s in COMPANIES}
    for file in [cache(".inputs.json"), cache(".eps.json")]:
        if file.exists():
            data = json.loads(file.read_text())
            for s, rows in (data[1] if isinstance(data, list) else data).items():
                history[s].update(rows)
    for s, rows in events.items():
        history[s].update({str(k): v for k,v in rows.items()})
    cache(".eps.json").write_text(json.dumps(history))


def backfill():
    history = json.loads(cache(".eps.json").read_text())
    # Extend the multi-report cohort with explicitly dated quarterly queries.
    for s, rows in history.items():
        if len(rows)<4:
            continue
        for year in (2022,2023):
            for q in range(1,5):
                prefix = f"{year}-{(q-1)*3+1:02}"
                if any(prefix <= iso(int(d))[:7] <= f"{year}-{q*3:02}" for d in rows):
                    continue
                for d,v in earnings(s,f"q{q}-{year}").items():
                    if iso(d).startswith(str(year)):
                        rows.setdefault(str(d),v)
        merge({s:rows})
        print(s,len(rows),flush=True)


def allocate(scores):
    # Fixed 5% sleeves. Leave unused capital in cash.
    counts = Counter()
    weights = {}
    for s in sorted(scores, key=lambda s: (-scores[s], s)):
        sector = COMPANIES[s]["sector"]
        if scores[s] >= .5 and counts[sector] < 4:
            weights[s] = .05
            counts[sector] += 1
            if len(weights) == 20:
                break
    return weights


def simulate(targets, bars, days, bps):
    cash, peak, drawdown, previous = 1., 1., 0., 1.
    shares, daily, curve = {}, [], []
    turnover = 0.
    for d in days:
        held = {s: qty*bars[s][d] for s,qty in shares.items()}
        equity = cash+sum(held.values())
        if d in targets or d == days[-1]:
            weights = {} if d == days[-1] else targets[d]
            # Solve for post-fee capital so a full allocation never borrows.
            net = equity
            for _ in range(10):
                traded = sum(abs(net*weights.get(s,0)-held.get(s,0)) for s in held.keys() | weights.keys())
                net = equity-traded*bps/10000
            turnover += traded/equity
            shares = {s: net*w/bars[s][d] for s,w in weights.items()}
            cash = net*(1-sum(weights.values()))
            equity = net
        daily.append(equity/previous-1)
        previous = equity
        peak = max(peak,equity)
        drawdown = min(drawdown,equity/peak-1)
        if d == days[-1] or iso(d)[:7] != iso(days[len(daily)])[:7]:
            curve.append([iso(d),round(equity,6)])
    return dict(total=equity-1, drawdown=drawdown, turnover=turnover,
                volatility=statistics.stdev(daily)*252**.5, curve=curve)


def study(bars, days, vectors, h, universe=COMPANIES):
    books = {name:{} for name in ("Logistic regression","LightGBM","Momentum","SPY")}
    last = None
    for i in range(280,len(days)-h,h):
        d = days[i]
        quarter = (iso(d)[:4], (int(iso(d)[5:7])-1)//3)
        if quarter != last:
            train = [dict(x=vectors[t,s],r=bars[s][days[t+h]]/bars[s][days[t]]-1)
                     for t in range(i-h-252,i-h) for s in universe]
            models = fit(train)
            last = quarter
        batch = [dict(x=vectors[i,s]) for s in universe]
        predict(models,batch)
        for name,j in [("Logistic regression",4),("LightGBM",5),("Momentum",1)]:
            scores = {s: row["p"][j] if j!=1 else .5+row["x"][0]
                      for s,row in zip(universe,batch)}
            books[name][d] = allocate(scores)
    books["SPY"][days[280]] = {"SPY":1}
    period = days[280:i+h+1]
    return dict(first=iso(period[0]),last=iso(period[-1]),cycles=len(books["Momentum"]),
                costs={cost:{name:simulate(book,bars,period,cost) for name,book in books.items()}
                       for cost in (0,10,25)})


def run():
    def read(suffix):
        return {s:{int(d):v for d,v in rows.items()}
                for s,rows in json.loads(cache(suffix).read_text()).items()}
    bars, events = read(".five.json"), read(".eps.json")
    days = sorted(d for d in bars["SPY"] if d < time.time()//DAY)
    if len(days)<1200 or any(set(days)-set(b) for b in bars.values()):
        raise ValueError("Need complete five-year history on SPY sessions")
    extra = factors({s:bars[s] for s in COMPANIES},events,days,bars["^TNX"],bars["^VIX"])
    coverage = {}
    for year in sorted({iso(d)[:4] for d in days[7:]}):
        coverage[year] = statistics.mean(x[3] for (d,s),x in extra.items() if iso(d).startswith(year))
    vectors = {(i,s):features(bars[s],days,i,[])+extra[d,s]
               for i,d in enumerate(days) if i>=7 for s in COMPANIES}
    report = dict(first=iso(days[0]),last=iso(days[-1]),sessions=len(days),coverage=coverage,
                  issuers=len(COMPANIES), horizons={})
    print(report,flush=True)
    for h in HORIZONS:
        result = study(bars,days,vectors,h)
        report["horizons"][h] = result
        print(h,{k:round(v["total"],4) for k,v in result["costs"][10].items()},flush=True)
    output = Path(__file__).resolve().parents[1]/"frontend/src/workspaces/portfolio.json"
    output.write_text(json.dumps(report,allow_nan=False)+"\n")


if __name__ == "__main__":
    refresh()
    backfill()
    run()
