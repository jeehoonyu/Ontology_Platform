"""Expanding, date-purged evaluation. Training imports stay outside the web process."""
import hashlib
import json
import math
import random
import statistics
import time
from collections import defaultdict
from datetime import date

from app.market_archive import COMPANIES, DAY
from app.market_ops import exclusive, path, session

NAMES = ("Majority", "Momentum", "FinBERT", "Combined", "Logistic regression", "LightGBM")
HORIZONS = (1, 5, 20)
SCHEMA = """
CREATE TABLE IF NOT EXISTS phase4_signals(
 symbol TEXT, day INTEGER, horizon INTEGER, created REAL, model TEXT, features TEXT,
 training TEXT, predictions TEXT, PRIMARY KEY(symbol,day,horizon));
CREATE TABLE IF NOT EXISTS phase4_results(
 symbol TEXT, day INTEGER, horizon INTEGER, settled REAL, realized REAL,
 PRIMARY KEY(symbol,day,horizon));
"""


def iso(day):
    return date.fromordinal(date(1970,1,1).toordinal()+day).isoformat()


def prices_and_news(db, cutoff):
    prices, by_day = defaultdict(dict), defaultdict(list)
    for s, d, p, seen in db.execute("SELECT symbol,day,price,seen FROM closes WHERE seen<=?", (cutoff,)):
        if s in COMPANIES and p > 0 and d < cutoff//DAY:
            prices[s][d] = p
    # Yahoo closes in the same response share one split basis. Reconcile pre-split
    # archive rows with fresh bars without overwriting the first-observed record.
    actions = path().with_suffix(".actions.json")
    if actions.exists():
        for s, item in json.loads(actions.read_text()).items():
            if not item:
                continue
            bars, splits = item
            for event in splits.values():
                ex = event["date"]//DAY
                ratio = event["denominator"]/event["numerator"]
                for d, original in prices[s].items():
                    adjusted = bars.get(str(d))
                    if d < ex and adjusted and math.isclose(original*ratio, adjusted, rel_tol=.001):
                        prices[s][d] = adjusted
    for s, published, seen, score in db.execute("""SELECT symbol,published,seen,score FROM news
        WHERE seen<=? AND published<=? AND model='FinBERT' AND score IS NOT NULL ORDER BY digest""",
                                              (cutoff,cutoff)):
        by_day[s, int(published//DAY)].append((seen, score))
    return prices, by_day


def calendar(first, last):
    dates = []
    d = session(first, 1)
    while d <= last:
        dates.append(d)
        d = session(d+1, 1)
    return dates


def features(bars, days, i, news):
    previous = [bars.get(d) for d in days[i-7:i-1]]
    if len(previous)!=6 or not all(previous):
        return None
    changes = [b/a-1 for a,b in zip(previous,previous[1:])]
    return [changes[-1], previous[-1]/previous[0]-1, statistics.pstdev(changes),
            statistics.fmean(news) if news else 0, math.log1p(len(news))]


def fit(train):
    import numpy as np
    import lightgbm as lgb
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    x = np.array([r["x"] for r in train])
    y = np.array([int(r["r"]>0) for r in train])
    lr = make_pipeline(StandardScaler(),LogisticRegression(alpha=1,max_iter=500)).fit(x,y)
    tree = lgb.train(dict(objective="binary",learning_rate=.05,num_leaves=7,min_data_in_leaf=20,
                          num_threads=1,seed=42,verbosity=-1,deterministic=True,force_col_wise=True),
                     lgb.Dataset(x,label=y),num_boost_round=40)
    scaler, model = lr.steps[0][1],lr.steps[1][1]
    weights = dict(mean=scaler.mean_.tolist(), scale=scaler.scale_.tolist(),
                   coef=model.coef_[0].tolist(), bias=float(model.intercept_[0]),
                   trees=tree.model_to_string(), majority=int(y.mean()>=.5))
    return weights, lr, tree


def predict(models, rows):
    weights, lr, tree = models
    x = [row["x"] for row in rows]
    majority = weights["majority"]
    for row, p, q in zip(rows,lr.predict_proba(x)[:,1],tree.predict(x,num_threads=1),strict=True):
        a,b = int(row["x"][0]>0),int(row["x"][3]>0)
        row["p"] = [majority,a,b,a if a==b else majority,float(p),float(q)]


def eligible(train):
    return (len(train)>=50 and len({r["day"] for r in train})>=5
            and len({r["r"]>0 for r in train})==2)


def evaluate(rows, days, h):
    history, tests, all_prices = [], [], []
    for d in days:
        today = rows.get(d, [])
        train = [r for r in history if r["exit"]<d]
        if today and eligible(train):
            candidates = [r for r in today if r["x"][4]]
            if candidates:
                predict(fit(train),candidates)
                tests.extend(candidates)
            all_prices.extend(dict(r,p=[0,int(r["x"][0]>0)]) for r in today)
        history.extend(r for r in today if r["x"][4])
    return tests, all_prices, history


def accuracy(rows, j):
    return statistics.fmean((r["p"][j]>=.5)==(r["r"]>0) for r in rows)


def metrics(rows, j):
    if not rows:
        return {}
    actual = [r["r"]>0 for r in rows]
    probs = [r["p"][j] for r in rows]
    recall = []
    for side in (False,True):
        hits = [(p>=.5)==y for p,y in zip(probs,actual) if y==side]
        recall.append(statistics.fmean(hits) if hits else None)
    free, opportunities, turnover, gross, trades = {},0,0,0,0
    for row in sorted(rows,key=lambda r:r["day"]):
        if row["day"] < free.get(row["s"],0):
            continue
        free[row["s"]] = row["exit"]
        opportunities += 1
        if row["p"][j]>=.5:
            gross += row["r"]
            turnover += 2+row["r"]
            trades += 1
    result = dict(n=len(rows), accuracy=accuracy(rows,j), down=recall[0], up=recall[1],
                  balanced=statistics.fmean(recall) if None not in recall else None,
                  trades=trades, opportunities=opportunities, gross=gross/opportunities,
                  turnover=turnover/opportunities, net10=(gross-turnover*.001)/opportunities)
    if j>=4:
        result["brier"]=statistics.fmean((p-y)**2 for p,y in zip(probs,actual))
        bins = defaultdict(list)
        for p,y in zip(probs,actual):
            bins[min(4,int(p*5))].append((p,y))
        result["calibration"]=[dict(n=len(b),predicted=statistics.fmean(p for p,y in b),
                                    actual=statistics.fmean(y for p,y in b)) for _,b in sorted(bins.items())]
    return result


def interval(rows, j, base, h):
    grouped = defaultdict(list)
    for r in rows:
        correct = lambda k: int((r["p"][k]>=.5)==(r["r"]>0))
        grouped[r["day"]].append(correct(j)-correct(base))
    days = sorted(grouped)
    size = max(5,h)
    if len(days)<size*2:
        return None
    rng = random.Random(42)
    values = []
    for _ in range(1000):
        sample = []
        while len(sample)<len(days):
            start = rng.randrange(len(days)-size+1)
            sample.extend(days[start:start+size])
        values.append(statistics.fmean(x for d in sample[:len(days)] for x in grouped[d]))
    values.sort()
    return [values[24],values[974]]


def summary(rows, h):
    days = sorted({r["day"] for r in rows})
    out = dict(n=len(rows),dates=len(days),issuers=len({r["s"] for r in rows}))
    if not rows:
        return out
    base = max(range(4),key=lambda k:accuracy(rows,k))
    out.update(first=iso(days[0]),last=iso(days[-1]),baseline=NAMES[base],
               models={name:metrics(rows,j) for j,name in enumerate(NAMES)})
    for j in (4,5):
        out["models"][NAMES[j]]["interval"]=interval(rows,j,base,h)
    for field,fn in [("month",lambda r:iso(r["day"])[:7]),("sector",lambda r:COMPANIES[r["s"]]["sector"])]:
        groups = defaultdict(list)
        for r in rows:
            groups[fn(r)].append(r)
        out[field]={k:dict(n=len(v), accuracy={name:accuracy(v,j) for j,name in enumerate(NAMES)})
                    for k,v in sorted(groups.items())}
    return out


def persist(db, prices, dates, h, history, live, cutoff):
    weights, lr, tree = fit(history)
    blob = json.dumps(weights,sort_keys=True).encode()
    signature = hashlib.sha256(blob).hexdigest()
    folder = path().parent/"forecast-models"
    folder.mkdir(exist_ok=True)
    (folder/(signature+".json")).write_bytes(blob)
    if live:
        predict((weights,lr,tree),live)
    train_dates = json.dumps(sorted({r["day"] for r in history}))
    with db:
        for row in live:
            created = time.time()
            if created >= row["day"]*DAY+13*3600:
                continue
            db.execute("INSERT OR IGNORE INTO phase4_signals VALUES (?,?,?,?,?,?,?,?)",
                       (row["s"],row["day"],h,created,signature,
                        json.dumps(dict(cutoff=cutoff,x=row["x"])),train_dates,json.dumps(row["p"])))
        for s,d in db.execute("""SELECT symbol,day FROM phase4_signals WHERE horizon=? AND NOT EXISTS
             (SELECT 1 FROM phase4_results r WHERE r.symbol=phase4_signals.symbol AND
              r.day=phase4_signals.day AND r.horizon=phase4_signals.horizon)""",(h,)):
            if d not in dates:
                continue
            i=dates.index(d)
            if i+h<len(dates) and all(t in prices[s] for t in dates[i:i+h+1]):
                db.execute("INSERT INTO phase4_results VALUES (?,?,?,?,?)",
                           (s,d,h,time.time(),prices[s][dates[i+h]]/prices[s][d]-1))
    actual=[]
    for s,d,p,r in db.execute("""SELECT symbol,day,predictions,realized FROM phase4_signals
            JOIN phase4_results USING(symbol,day,horizon) WHERE horizon=? ORDER BY day,symbol""",(h,)):
        actual.append(dict(s=s,day=d,p=json.loads(p),r=r,exit=dates[dates.index(d)+h]))
    count=db.execute("SELECT count(*) FROM phase4_signals WHERE horizon=?",(h,)).fetchone()[0]
    return dict(hash=signature, training=len(history), recorded=count, observed=summary(actual,h))


def run(db):
    cutoff=time.time()
    db.executescript(SCHEMA)
    prices, news = prices_and_news(db,cutoff)
    today=int(cutoff//DAY)
    dates=calendar(min(min(p) for p in prices.values() if p),today-1)
    target=session(today,1)
    report=dict(generated=cutoff,sessions=len(dates),first=iso(dates[0]),last=iso(dates[-1]),
                missing=sum(d not in prices[s] for s in COMPANIES for d in dates), horizons={})
    for h in HORIZONS:
        rows=defaultdict(list)
        live=[]
        for i,d in enumerate(dates+[target]):
            if i<7:
                continue
            for symbol in COMPANIES:
                bars=prices[symbol]
                scores=[v for t in range(dates[i-1],d) for seen,v in news[symbol,t]
                        if d!=target or seen<cutoff]
                x=features(bars,dates,i,scores)
                if x is None:
                    continue
                if d==target:
                    if scores and today==target and cutoff<target*DAY+13*3600:
                        live.append(dict(s=symbol,day=d,x=x))
                elif i+h<len(dates) and all(t in bars for t in dates[i:i+h+1]):
                    end=dates[i+h]
                    rows[d].append(dict(s=symbol,day=d,x=x,exit=end,r=bars[end]/bars[d]-1))
        tests, all_prices, history=evaluate(rows,dates,h)
        result=dict(backfill=summary(tests,h),all_prices=metrics(all_prices,1), recorded=0, observed=summary([],h))
        if eligible(history):
            result.update(persist(db,prices,dates,h,history,live,cutoff))
        report["horizons"][str(h)]=result
        if __name__=="__main__":
            print(h,result["backfill"]["n"],result["recorded"],flush=True)
    file=path().with_suffix(".forecast.json")
    tmp=file.with_suffix(".tmp")
    tmp.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    tmp.replace(file)
    return report


if __name__=="__main__":
    with exclusive() as db:
        run(db)
