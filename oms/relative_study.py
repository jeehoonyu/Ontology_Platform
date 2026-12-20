"""Retrospective relative forecasts on a frozen, local dataset."""
import json
import statistics
from collections import defaultdict
from pathlib import Path

from historical_dataset import load, store, encode, sha, path, COMPANIES
from portfolio_study import allocate, simulate
from train_forecasts import fit, predict, features, iso, metrics, interval
from validate_factors import factors

TARGETS = ("Absolute","Market relative","Sector relative")
VARIANTS = ("Price","Sector","Market indicators")


def excess(values, benchmark, groups, target):
    if target=="Absolute":
        return values
    if target=="Market relative":
        return {s:v-benchmark for s,v in values.items()}
    if target!="Sector relative":
        raise ValueError(target)
    result = {}
    for group in groups:
        total = sum(values[s] for s in group)
        for s in group:
            result[s] = values[s]-(total-values[s])/(len(group)-1)
    return result


def regime(bars, days, i):
    values = [bars[d] for d in days[i-22:i-1]]
    volatility = statistics.stdev(b/a-1 for a,b in zip(values,values[1:]))*252**.5
    return ("Rising" if values[-1]>values[0] else "Falling"),volatility


def score(rows,h):
    out = {}
    for j,name in ((0,"Majority"),(1,"Momentum"),(4,"Logistic"),(5,"LightGBM")):
        full = metrics(rows,j)
        out[name] = {k:full[k] for k in ("accuracy","balanced","brier","calibration") if k in full}
        if j>=4:
            out[name]["interval"] = interval(rows,j,1,h)
    return out


def experiment(bars,days,symbols,groups,x,states,period,h,target,variant,artifacts):
    end = period[-1]
    labels = {}
    for i in range(22,end-h+1):
        values = {s:bars[s][days[i+h]]/bars[s][days[i]]-1 for s in symbols}
        spy = bars["SPY"][days[i+h]]/bars["SPY"][days[i]]-1
        labels[i] = excess(values,spy,groups,target)
    length = (5,7,13)[VARIANTS.index(variant)]
    model_quarter = None
    rows, regimes = [],defaultdict(list)
    books = {k:{} for k in ("Logistic","LightGBM","Scaled LightGBM","Momentum","Equal weight","SPY")}
    books["SPY"][days[period[0]]] = {"SPY":1}
    for i in range(period[0],end,h):
        day = days[i]
        quarter = (iso(day)[:4],(int(iso(day)[5:7])-1)//3)
        if quarter!=model_quarter:
            train = range(i-h-252,i-h)
            models = fit([dict(x=x[t,s][:length],r=labels[t][s]) for t in train for s in symbols])
            signature = store(encode(models[0]))
            model_quarter = quarter
            median = statistics.median(states[t][1] for t in train)
        trend,vol = states[i]
        state = trend+(" / high" if vol>median else " / low")
        batch = [dict(day=day,s=s,x=x[i,s][:length],r=labels[i][s],exit=days[i+h]) for s in symbols]
        predict(models,batch)
        rows.extend(batch)
        regimes[state].extend(batch)
        if variant!=VARIANTS[-1]:
            continue
        for j,name in ((4,"Logistic"),(5,"LightGBM")):
            books[name][day] = allocate({r["s"]:r["p"][j] for r in batch})
        books["Momentum"][day] = allocate({s:.5+x[i,s][0] for s in symbols})
        books["Scaled LightGBM"][day] = {s:w*min(1,.15/max(vol,.0001)) for s,w in books["LightGBM"][day].items()}
        books["Equal weight"][day] = dict.fromkeys(symbols,1/len(symbols))
        artifacts.append(dict(day=day,cutoff=days[i-2],model=signature,trainEnd=days[train[-1]+h],
                              state=state,weights={k:v[day] for k,v in books.items() if day in v},
                              scores={r["s"]:r["p"] for r in batch}))
    result = dict(n=len(rows),scores=score(rows,h) if variant==VARIANTS[-1] else
                  {name:dict(accuracy=metrics(rows,j)["accuracy"]) for j,name in ((4,"Logistic"),(5,"LightGBM"))})
    if variant==VARIANTS[-1]:
        result["regimes"] = {state:dict(dates=len(group)//len(symbols),accuracy=metrics(group,5)["accuracy"])
                             for state,group in regimes.items()}
        result["books"] = {}
        for cost in (0,10,25,50):
            portfolio = {}
            for name,book in books.items():
                m = simulate(book,bars,days[period[0]:end+1],cost)
                m.pop("curve")
                portfolio[name] = m
            result["books"][str(cost)] = portfolio
    return result


def run():
    source = json.loads(path().with_suffix(".quality.json").read_bytes())["version"]
    manifest = load(source)
    data = load(manifest["normalized"])
    days = data["days"]
    groups = defaultdict(list)
    for s,c in load(manifest["inputs"]["universe"]).items():
        groups[c["sector"]].append(s)
    groups = [g for g in groups.values() if len(g)>1]
    symbols = sorted(s for group in groups for s in group)
    bars = {s:dict(zip(days,item["wealth"])) for s,item in data["prices"].items()}
    quotes = {s:dict(zip(days,item["close"])) for s,item in data["prices"].items()}
    extra = factors({s:quotes[s] for s in symbols},{s:{} for s in symbols},days,quotes["^TNX"],quotes["^VIX"])
    x = {(i,s):features(quotes[s],days,i,[])+extra[d,s] for i,d in enumerate(days) if i>=22 for s in symbols}
    states = {i:regime(bars["SPY"],days,i) for i in range(22,len(days))}
    period = (300,300+((len(days)-301)//20)*20)
    report = dict(source=source,first=iso(days[period[0]]),last=iso(days[period[-1]]),issuers=len(symbols),
                  vectors=store(encode({str(i):{s:x[i,s] for s in symbols} for i in range(22,len(days))})),
                  code=sha(Path(__file__).read_bytes()),results={})
    for h in (20,5,1):
        results = report["results"][str(h)] = {}
        for target in TARGETS:
            records = []
            result = results[target] = {}
            for variant in VARIANTS:
                result[variant] = experiment(bars,days,symbols,groups,x,states,period,h,target,variant,records)
            result["ledger"] = store(encode(records))
            print(h,target,result[variant]["books"]["10"]["LightGBM"]["total"],flush=True)
    report["reportHash"] = store(encode(report))
    temp = path().with_suffix(".relative.tmp")
    temp.write_bytes(encode(report))
    temp.replace(path().with_suffix(".relative.json"))


if __name__=="__main__":
    run()
