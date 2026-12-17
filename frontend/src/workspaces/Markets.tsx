import { ForecastLab } from "./ForecastLab";
import { FinancialGraph } from "./FinancialGraph";
import { CollectionHealth } from "./CollectionHealth";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

type Snapshot = {
  symbol: string; fetched: number; inference?: string;
  quote: null | {name:string; currency:string; price:number; asof:number; points:[number,number][]};
  archive?: null | {item_id:string; title:string; url:string; published:number; company_score?:number; company_method?:string}[];
  history?: {evidence?:string[]; time:number; count:number; score:number; move:number|null}[];
  relationships?: {kind:string; source:string; target:string}[];
  finbert_unavailable?:boolean;
  stories: null | {clause?:string; company_score?:number; company_method?:string; company_label?:string; tone?:string; probabilities?:number[]; item_id:string; title:string; url:string; published:number; score:number|null; method:string; modeled:boolean}[];
};
const date = (seconds:number) => new Date(seconds*1000).toLocaleString();
const signed = (n:number) => (n > 0 ? "+" : "") + n.toFixed(2);

type Hits = {finbert:number; price:number; combined:number; majority:number};
type Total = Hits & {forecasts:number; covered:number};
type Coverage = {
  universe:Record<string,{issuer:string; sector:string}>;
  summary:null|{updated:number; companies:Record<string,{news:number; prices:number}>; observed:Total; backfill:Total};
};

function Comparison({hits,n}:{hits:Hits; n:number}) {
  if (!n) return <p>No matched forecasts yet.</p>;
  return <div>
    {([["FinBERT",hits.finbert],["Price only",hits.price],["Combined",hits.combined],["Majority",hits.majority]] as const)
      .map(([label,value])=><p key={label}>{label} · <strong>{(100*value/n).toFixed(1)}%</strong> ({value}/{n})</p>)}
    <small>Same forecast dates. Price uses lagged momentum. Combined weights both signals by past performance.</small>
  </div>;
}

type Trial = {
  comparison?:{hits:Hits; folds:{time:number; finbert:boolean; price:boolean; combined:boolean; actual:boolean}[]};
  samples:number; hits:number; majority:number;
  folds:{time:number; train:number; predicted:boolean; actual:boolean; baseline:boolean}[];
};
type Archive = {
  relationships?:{sector:string; industry:string; competitors:Record<string,string>; peers:string[]};
  listing:{issuer:string; cik:string; security:string|null; exchange:string|null; filing:string|null; verified:number|null};
  closes:number; count:number; observed:Trial; backfill:Trial;
  recent:{digest:string; title:string; url:string; published:number; seen:number; clause?:string}[];
};

function ArchivePanel({symbol,choose}:{symbol:string; choose:(s:string)=>void}) {
  const [observed,setObserved] = useState(true);
  const query = useQuery({
    queryKey:["financial-archive",symbol],
    queryFn:()=>api<{archive:Archive|null}>("/financial/archive?symbol="+encodeURIComponent(symbol)),
    refetchInterval:60000, retry:false
  });
  const data = query.data?.archive;
  if (query.isError) return <p>Archive unavailable.</p>;
  if (!data) return query.isLoading ? null : <p>No saved history for {symbol}.</p>;
  const {listing,recent,relationships} = data;
  const trial = observed ? data.observed : data.backfill;
  const n = trial.folds.length;
  return <section aria-label="Saved financial history">
    <h3>Saved history · {symbol}</h3>
    <p>{data.count} news records · {data.closes} daily closes</p>
    {listing.filing && listing.verified ? <>
    <p>{listing.issuer} (CIK {listing.cik}) → {listing.security} → {listing.exchange} · {symbol}</p>
    <a href={listing.filing} target="_blank" rel="noopener noreferrer">Verified in SEC filing</a>
    <p><small>Verified {date(listing.verified)}. Story mentions remain unverified.</small></p>
    </> : <p>{listing.issuer} · CIK {listing.cik} · Listing unverified</p>}
    {relationships && <>
      <p>{relationships.sector} → {relationships.industry}</p>
      {Object.entries(relationships.competitors).map(([ticker,url])=><p key={ticker}>
        Competitor <button type="button" onClick={()=>choose(ticker)}>{ticker}</button> · <a href={url} target="_blank" rel="noopener noreferrer">Filing evidence</a>
      </p>)}
      {!!relationships.peers.length && <details><summary>Industry peers ({relationships.peers.length})</summary>
        {relationships.peers.map(s=><button key={s} type="button" onClick={()=>choose(s)}>{s}</button>)}
      </details>}
    </>}
    <h3>Walk-forward validation</h3>
    <label>News timing <select value={observed?"seen":"published"} onChange={e=>setObserved(e.target.value==="seen")}>
      <option value="seen">First observed</option><option value="published">Publication time (backfill)</option>
    </select></label>
    {!observed && <p>Retrospective search. Historical availability is unknown.</p>}
    {trial.comparison && <details><summary>Compare models for {symbol}</summary>
      <Comparison hits={trial.comparison.hits} n={trial.comparison.folds.length}/>
      {trial.comparison.folds.map(f=><p key={f.time}>
        {new Date(f.time*1000).toLocaleDateString("en-CA",{timeZone:"UTC"})} · FinBERT {f.finbert?"↑":"↓"} · Price {f.price?"↑":"↓"} · Combined {f.combined?"↑":"↓"} · Actual {f.actual?"↑":"↓"}
      </p>)}
    </details>}
    <p>{trial.samples} completed signals · {n} predictions</p>
    {n ? <>
      <strong>Direction matched {trial.hits}/{n} · Majority baseline {trial.majority}/{n}</strong>
      <details><summary>Inspect predictions</summary>
        {[...trial.folds].reverse().map(f=><p key={f.time}>
          {new Date(f.time*1000).toLocaleDateString("en-CA",{timeZone:"UTC"})} · {f.train} training examples · Forecast {f.predicted?"up":"down"} · Actual {f.actual?"up":"down"} · Baseline {f.baseline?"up":"down"}
        </p>)}
      </details>
    </> : <p>Waiting for five settled training signals and a later test outcome.</p>}
    <small>Each session uses earlier settled returns to choose direct or inverse FinBERT sentiment. Only nonzero signals and returns count.</small>
    <details><summary>Latest saved headlines ({recent.length})</summary>
      {recent.map(s=><p key={s.digest}><a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a>
        <br/>Published {date(s.published)} · First seen {date(s.seen)}<br/>{s.clause?"Candidate mention":"No explicit match"}</p>)}
    </details>
  </section>;
}

export function Markets() {
  const [mode,setMode] = useState<"observed"|"backfill">("observed");
  const coverage = useQuery({queryKey:["market-coverage"], queryFn:()=>api<Coverage>("/financial/coverage"), retry:false, refetchInterval:60000});
  const summary = coverage.data?.summary;
  const total = summary?.[mode];
  const [ticker, setTicker] = useState("AAPL");
  const [symbol, setSymbol] = useState(ticker);
  const [days, setDays] = useState(22);
  const [tone, setTone] = useState("All");
  const [auto, setAuto] = useState(true);
  const query = useQuery({
    queryKey:["financial-market", symbol],
    queryFn: () => api<Snapshot>("/financial/market?symbol="+encodeURIComponent(symbol)),
    refetchInterval:auto ? 60000 : false, retry:false
  });
  const data = query.data;
  const quote = data?.quote;
  const points = (quote?.points ?? []).filter((_, i, all) => !days || i >= all.length - days);
  const values = points.map(p => p[1]);
  const low = Math.min(...values), high = Math.max(...values);
  const stories = data?.stories ?? [];
  const evidence = [...stories,...(data?.archive ?? [])];
  const history = (data?.history ?? []).filter(row=>row.time >= points[0]?.[0]);
  const completed = history.filter(row=>row.move != null && row.move !== 0 && row.score !== 0);
  const hits = completed.filter(row=>row.score * row.move! > 0).length;
  const x = (t:number) => 5+490*points.findIndex(p=>p[0]===t)/(points.length-1);
  const scores = stories.flatMap(s => s.score === null ? [] : [s.score]);
  const sentiment = (s:number|null) => s === null ? "Unscored" : s > 0 ? "Positive" : s < 0 ? "Negative" : "Neutral";
  const visible = stories.filter(s => tone === "All" || (s.tone ?? sentiment(s.score)) === tone);
  function choose(next:string) {
    setSymbol(next); setTicker(next); setTone("All");
  }
  return <section className="markets" aria-label="Financial dashboard">
    <form onSubmit={e => {
      e.preventDefault();
      const next = ticker.toUpperCase();
      if (next === symbol) void query.refetch();
      choose(next);
    }}>
      <label>Symbol <input required pattern="[a-zA-Z][a-zA-Z0-9.\-]{0,11}" maxLength={12}
        value={ticker} onChange={e => setTicker(e.target.value)} /></label>
      <button type="submit">Load symbol</button>
      <button type="button" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh</button>
      <label><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} /> Refresh every minute</label>
    </form>
    <CollectionHealth />
    <ForecastLab />
    <FinancialGraph symbol={symbol}/>
    {coverage.data && <details><summary>Company coverage and model comparison</summary>
      <label>Tracked company <select value={symbol} onChange={e=>choose(e.target.value)}>
        {!coverage.data.universe[symbol] && <option value={symbol}>{symbol}</option>}
        {Object.entries(coverage.data.universe).map(([s,row])=><option key={s} value={s}>{s} · {row.issuer}</option>)}
      </select></label>
      {summary && total ? <>
        <p>{Object.keys(summary.companies).length} archived · Last run {date(summary.updated)}</p>
        <label>Benchmark timing <select value={mode} onChange={e=>setMode(e.target.value==="observed"?"observed":"backfill")}>
          <option value="observed">First observed</option><option value="backfill">Publication time (retrospective)</option>
        </select></label>
        <p>{total.forecasts} forecasts across {total.covered} companies</p>
        <Comparison hits={total} n={total.forecasts}/>
      </> : <p>Waiting for collection summary.</p>}
    </details>}
    {query.isFetching && <p role="status">Updating {symbol}…</p>}
    {query.isError && <p role="alert">Update failed. {data && "Showing the previous snapshot."} Try Refresh.</p>}
    {!data && <ArchivePanel choose={choose} key={symbol} symbol={symbol} />}
    {data && <>
      <p>Yahoo Finance · May be delayed · Checked {date(data.fetched)} · Cached for up to one minute</p>
      <div className="market-grid">
        <section>
          <h2>{symbol} · {quote?.name ?? "Quote unavailable"}</h2>
          {quote ? <>
            <strong className="market-price">{quote.price.toLocaleString(undefined,{maximumFractionDigits:5})} {quote.currency}</strong>
            <p>Last trade {date(quote.asof)}</p>
            <label>Price history <select value={days} onChange={e => setDays(Number(e.target.value))}>
              <option value={5}>5 sessions</option><option value={22}>22 sessions</option><option value={0}>3 months</option>
            </select></label>
            {points.length > 1 ? <>
              <svg viewBox="0 0 500 200" role="img" aria-label={symbol+" daily prices"}>
                {[20,100,180].map(y => <path key={y} d={"M0 "+y+" H500"} stroke="var(--border-subtle-cool)" />)}
                <polyline fill="none" stroke="var(--palette-blue-2)" strokeWidth="3" points={values.map((v,i) =>
                  (5+490*i/(points.length-1))+","+(high===low ? 100 : 180-160*(v-low)/(high-low))).join(" ")} />
              </svg>
              <p>Low {low.toFixed(2)} · High {high.toFixed(2)} · Change {signed(values.at(-1)!-values[0])} {quote.currency}</p>
              <h3>{symbol} company sentiment</h3>
              <small>Prior news by session · −1 to +1 · Blank sessions have no matching scores.</small>
              {data.archive !== undefined && <p>{data.archive ? "Includes Google News search · "+data.archive.length+" additional results" : "Google News history unavailable"}</p>}
              {history.length ? <>
                <svg viewBox="0 0 500 110" role="img" aria-label={symbol+" company sentiment trend"}>
                  <path d="M0 55 H500" stroke="var(--border-subtle-cool)" />
                  {history.map(row=><g key={row.time} stroke="var(--palette-blue-2)">
                    <title>{date(row.time)} · {signed(row.score)} · {row.count} stories</title>
                    <path d={"M"+x(row.time)+" 55 v"+(-50*row.score)} strokeWidth="4"/>
                    <circle cx={x(row.time)} cy={55-50*row.score} r="3" fill="var(--palette-blue-2)"/>
                  </g>)}
                </svg>
                <small>{date(points[0][0])} — {date(points.at(-1)![0])}</small>
                <details><summary>Historical validation · {completed.length ? hits+" of "+completed.length+" directions matched" : "No directional outcomes"}</summary>
                  <p>Recent feed only. News since the previous session date and before 00:00 UTC on the selected session is compared with the following close-to-close return. Flat and pending outcomes are excluded. Retrospective only.</p>
                  {history.map(row=><div key={row.time}><p>{date(row.time)} · {row.count} stories · {signed(row.score)} → {row.move == null ? "Pending" : signed(row.move)+"%"}</p>
                    {evidence.filter(s=>row.evidence?.includes(s.item_id)).map(s=><p key={s.item_id}>
                      <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a> · {date(s.published)} · {s.company_method} {s.company_score != null && signed(s.company_score)}
                    </p>)}
                  </div>)}
                </details>
              </> : <p>No prior company scores in this window.</p>}
              <details><summary>Daily prices ({points.length} of {quote.points.length})</summary>
                {points.map(([t,v]) => <p key={t}>{date(t)} · {v.toFixed(3)}</p>)}
              </details>
            </> : <p>Insufficient price history.</p>}
          </> : <p>Check the ticker or retry when the feed is available.</p>}
          <ArchivePanel choose={choose} key={symbol} symbol={symbol} />
        </section>
        <section>
          <h2>News sentiment</h2>
          {data.finbert_unavailable && <p role="alert">FinBERT unavailable. Showing available fallback scores.</p>}
          <strong className="market-price">{scores.length ? signed(scores.reduce((a,b)=>a+b,0)/scores.length) : "No scores"}</strong>
          <p>{scores.length} of {stories.length} headlines scored · {stories.filter(s=>s.modeled).length} model scores</p>
          {data.inference && <p>Automatic scoring · {data.inference}</p>}
          <small>Mean score from −1 to +1. PhraseBank labels use the largest class probability. Sentence tone may differ from ticker impact. Stories may mention multiple companies.</small>
          <p><label>Sentiment <select value={tone} onChange={e => setTone(e.target.value)}>
            {["All","Positive","Neutral","Negative","Unscored"].map(t => <option key={t}>{t}</option>)}
          </select></label></p>
          {!data.stories ? <p role="alert">News unavailable. Try Refresh.</p> : !visible.length && <p>No matching headlines.</p>}
          {visible.map(s => <article key={s.item_id}>
            <a href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a>
            <p>{s.tone ?? sentiment(s.score)} {s.score !== null && signed(s.score)} · {s.method} · {date(s.published)}</p>
            {s.company_score != null && <p><strong>{symbol} · {s.company_label ?? sentiment(s.company_score)} {signed(s.company_score)}</strong> · {s.company_method} · “{s.clause}”</p>}
            {s.clause && data.relationships?.some(edge=>edge.source===s.item_id) && <details>
              <summary>Proposed ontology links</summary>
              {data.relationships.filter(edge=>edge.kind!=="story_issuer" || edge.source===s.item_id).map(edge=>
                <p key={edge.kind}>{edge.source===s.item_id ? "Story" : edge.source} → {edge.target}</p>)}
            </details>}
            {s.probabilities && <small>{["Negative", "Neutral", "Positive"].map((label,i) =>
              label+" "+(100*s.probabilities![i]).toFixed(1)+"%").join(" · ")}</small>}
          </article>)}
        </section>
      </div>
    </>}
  </section>;
}
