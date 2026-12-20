"""Local, content-addressed market research snapshots."""
import hashlib
import json
import math
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from app.market_ops import path
from train_forecasts import COMPANIES, DAY, iso

SYMBOLS = [*COMPANIES, "SPY", "^TNX", "^VIX"]


def root():
    return path().parent / "research-v1"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def store(raw):
    name = sha(raw)
    folder = root() / "objects"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if not target.exists():
        target.write_bytes(raw)
    if sha(target.read_bytes()) != name:
        raise ValueError("Corrupt object " + name)
    return name


def fetch(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?period1=1639958400&period2=1797638400&interval=1d&events=div%2Csplits"
    with urlopen(Request(url, headers={"User-Agent":"OntologyPlatform/1.0 (market research)"}),timeout=25) as response:
        raw = response.read()
    chart = json.loads(raw)["chart"]["result"][0]
    if chart["meta"]["symbol"] != symbol:
        raise ValueError(symbol)
    return dict(url=url, digest=store(raw), observed=int(time.time()))


def acquire():
    with ThreadPoolExecutor(4) as pool:
        sources = dict(zip(SYMBOLS,pool.map(fetch,SYMBOLS),strict=True))
    (root()/"sources.json").write_bytes(encode(sources))


PILOT = "AAPL JPM XOM JNJ WMT CAT AMZN NEE PLD DIS".split()


def supplementary():
    def request(item):
        key,url = item
        try:
            with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=15) as response:
                return key,dict(url=url,digest=store(response.read()),observed=int(time.time()))
        except OSError as exc:
            return key,dict(url=url,error=type(exc).__name__)
    urls = {s:f"https://api.stockanalysis.com/api/symbol/s/{s}/history?range=5Y" for s in [*COMPANIES,"SPY"]}
    urls.update({"eps-"+s:f"https://www.statmuse.com/money/ask/{s.lower()}-earnings-history" for s in PILOT})
    with ThreadPoolExecutor(3) as pool:
        refs = dict(pool.map(request,urls.items()))
    (root()/"supplement.json").write_bytes(encode(refs))
    print([k for k,r in refs.items() if "error" in r])


def load(digest):
    if len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Invalid snapshot ID")
    raw = (root()/"objects"/digest).read_bytes()
    if sha(raw) != digest:
        raise ValueError("Input hash mismatch")
    return json.loads(raw)


def utc(value):
    if not isinstance(value,str) or "T" not in value:
        raise ValueError("Explicit ISO timestamp required")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Ambiguous timestamp")
    return stamp.astimezone(timezone.utc).timestamp()


def as_of(records, cutoff):
    """Return latest eligible revisions by event key plus explicit exclusions."""
    selected, rejected = {}, []
    for i,r in enumerate(records):
        try:
            if not r["source"] or not math.isfinite(r["value"]):
                raise ValueError("Missing provenance or value")
            released, observed = utc(r["released"]), utc(r["observed"])
            revised = utc(r.get("corrected",r["released"]))
            if not released <= revised <= observed:
                raise ValueError("Invalid vintage order")
            if observed > cutoff:
                raise ValueError("Unavailable at cutoff")
            if r["kind"] == "eps":
                if not r["basis"] or not math.isfinite(r["estimate"]) or utc(r["consensus"]) >= released:
                    raise ValueError("Unverified pre-release estimate")
            elif r["kind"] != "macro":
                raise ValueError("Unknown series type")
            key = (r["kind"],r["id"],r["period"],r.get("basis"))
            if not all(key[:3]):
                raise ValueError("Missing event identity")
            if key not in selected or (revised, observed)>selected[key][:2]:
                selected[key] = revised,observed,r
        except (KeyError,ValueError,TypeError) as exc:
            rejected.append(dict(row=i,reason=str(exc)))
    return [item[2] for item in selected.values()],rejected


def build():
    from validate_factors import parse
    folder = Path(__file__).resolve().parent
    days = [int(utc(d+"T00:00:00Z")//DAY) for d in (folder/"xnys_sessions.txt").read_text().splitlines()]
    primary,secondary = [json.loads((root()/name).read_bytes()) for name in ("sources.json","supplement.json")]
    eps = {s:{int(d):v for d,v in rows.items()} for s,rows in json.loads(path().with_suffix(".eps.json").read_bytes()).items()}
    pilot = {}
    for s in PILOT:
        ref = secondary["eps-"+s]
        if "digest" not in ref:
            pilot[s] = dict(rows=0,reason="Unavailable")
            continue
        raw = (root()/"objects"/ref["digest"]).read_bytes()
        if sha(raw)!=ref["digest"]:
            raise ValueError("Pilot hash mismatch")
        pilot[s] = dict(rows=len(parse(s,raw.decode())),reason="No consensus timestamp")
    securities,prices,checks,exclusions = {},{},{},[]
    for s in SYMBOLS:
        chart = load(primary[s]["digest"])["chart"]["result"][0]
        q = chart["indicators"]
        rows = {ts//DAY:(c,a) for ts,c,a in zip(chart["timestamp"],q["quote"][0]["close"],
                                                q["adjclose"][0]["adjclose"],strict=True)}
        for d in set(rows)-set(days):
            exclusions.append([s,iso(d),"Outside frozen XNYS sample"])
        if any(d not in rows or not all(v and math.isfinite(v) and v>0 for v in rows[d]) for d in days):
            raise ValueError("Incomplete calendar for "+s)
        events = chart.get("events",{})
        prices[s] = dict(close=[rows[d][0] for d in days],adjusted=[rows[d][1] for d in days],
                         wealth=[rows[d][1]/rows[days[0]][1] for d in days],actions=events)
        if s.startswith("^"):
            continue
        info = COMPANIES.get(s,{})
        securities[s] = dict(id="fixed-v1/"+s,issuer=info.get("cik"),sector=info.get("sector"),
                              currency=chart["meta"]["currency"],venue=chart["meta"]["exchangeName"],
                              aliases=[dict(symbol=s,start=None,end=None)],membership=None,delisted=None)
        other = {r["t"]:r["c"] for r in load(secondary[s]["digest"])["data"]}
        mismatch = [iso(d) for d in days if not other.get(iso(d)) or abs(other[iso(d)]/rows[d][0]-1)>.005]
        checks[s] = mismatch
    vintage_file = path().with_suffix(".vintages.json")
    vintages = json.loads(vintage_file.read_bytes()) if vintage_file.exists() else []
    cutoff = min(r["observed"] for r in primary.values())
    accepted,rejected = as_of(vintages,cutoff)
    years = {}
    for year in range(2022,2027):
        periods = [q for q in range(1,5) if (year,q) < (int(iso(days[-1])[:4]),(int(iso(days[-1])[5:7])-1)//3+1)]
        annual = [d for d in days[7:] if iso(d).startswith(str(year))]
        by_symbol = {}
        for s in COMPANIES:
            reports = eps.get(s,{})
            covered = sum(any(days[i-2]-90<=t<=days[i-2] for t in reports)
                          for i in range(7,len(days)) if iso(days[i]).startswith(str(year)))
            verified = {row["period"] for row in accepted if row["kind"]=="eps" and
                        row["id"]==s and row["period"] in [f"{year}Q{q}" for q in periods]}
            by_symbol[s] = dict(eligible=len(periods),verified=len(verified),reported=sum(iso(t).startswith(str(year)) for t in reports),
                                fresh=covered,days=len(annual),sector=COMPANIES[s]["sector"])
        years[year] = by_symbol
    from importlib.metadata import version as package_version
    inputs = dict(packages={k:package_version(k) for k in ("scikit-learn","lightgbm","numpy")},vintages=store(encode(vintages)),cutoff=cutoff,primary=primary,secondary=secondary,calendar=store(encode(days)),universe=store(encode(COMPANIES)),
                  eps=store(encode(eps)),code={p:sha((folder/p).read_bytes()) for p in
                  ("historical_dataset.py","portfolio_study.py","validate_factors.py","train_forecasts.py")})
    data = dict(prices=prices,securities=securities,exceptions=checks,excluded=exclusions,days=days,accepted=accepted,quarantine=rejected)
    manifest = dict(schema=1,inputs=inputs,normalized=store(encode(data)),pilot=pilot,years=years,
                    revision=subprocess.check_output(["git","rev-parse","HEAD"],cwd=folder,text=True).strip(),
                    transforms="XNYS 4.13.4 / provider close / adjusted close rebased to 1 / tolerance 0.005")
    version = store(encode(manifest))
    print(version,[(s,len(v)) for s,v in checks.items() if v],flush=True)
    return version


def evaluate(version):
    from portfolio_study import study
    from train_forecasts import features,HORIZONS
    from validate_factors import factors
    manifest = load(version)
    if encode(COMPANIES)!=encode(load(manifest["inputs"]["universe"])):
        raise ValueError("Universe changed")
    for name,digest in manifest["inputs"]["code"].items():
        if sha(Path(__file__).with_name(name).read_bytes())!=digest:
            raise ValueError("Code changed: "+name)
    data = load(manifest["normalized"])
    days = data["days"]
    prices = data["prices"]
    bars = {s:dict(zip(days,b["close"])) for s,b in prices.items()}
    total = {s:dict(zip(days,b["wealth"])) for s,b in prices.items()}
    eps = {s:{int(k):v for k,v in rows.items()} for s,rows in load(manifest["inputs"]["eps"]).items()}
    cohort = [s for s in COMPANIES if len(eps.get(s,{}))>=20 and not data["exceptions"][s]]
    report = dict(quarantined=len(data["quarantine"]),version=version,first=iso(days[0]),last=iso(days[-1]),sessions=len(days),
                  discrepancies={s:len(v) for s,v in data["exceptions"].items() if v},
                  pilot=manifest["pilot"],years=manifest["years"],cohort=cohort,studies={})
    for key,universe,use_eps in [("full",list(COMPANIES),False),("restricted",cohort,True),("control",cohort,False)]:
        extra = factors({s:bars[s] for s in universe},eps if use_eps else {s:{} for s in universe},
                        days,bars["^TNX"],bars["^VIX"])
        vectors = {(i,s):features(bars[s],days,i,[])+extra[d,s]
                   for i,d in enumerate(days) if i>=7 for s in universe}
        report["studies"][key] = {}
        for h in HORIZONS:
            result = study(total,days,vectors,h,universe)
            report["studies"][key][str(h)] = {name:m["total"] for name,m in result["costs"][10].items()}
            print(key,h,report["studies"][key][str(h)],flush=True)
    report["reportHash"] = store(encode(report))
    tmp = path().with_suffix(".quality.tmp")
    tmp.write_bytes(encode(report))
    tmp.replace(path().with_suffix(".quality.json"))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay")
    parser.add_argument("--cached",action="store_true")
    args = parser.parse_args()
    if not args.replay and not args.cached:
        acquire()
        supplementary()
    evaluate(args.replay or build())
