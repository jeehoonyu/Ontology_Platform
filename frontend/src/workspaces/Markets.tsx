import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

type Snapshot = {
  symbol: string; fetched: number; inference?: string;
  quote: null | {name:string; currency:string; price:number; asof:number; points:[number,number][]};
  stories: null | {tone?:string; probabilities?:number[]; item_id:string; title:string; url:string; published:number; score:number|null; method:string; modeled:boolean}[];
};
const date = (seconds:number) => new Date(seconds*1000).toLocaleString();
const signed = (n:number) => (n > 0 ? "+" : "") + n.toFixed(2);

export function Markets() {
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
  const scores = stories.flatMap(s => s.score === null ? [] : [s.score]);
  const sentiment = (s:number|null) => s === null ? "Unscored" : s > 0 ? "Positive" : s < 0 ? "Negative" : "Neutral";
  const visible = stories.filter(s => tone === "All" || (s.tone ?? sentiment(s.score)) === tone);
  return <section className="markets" aria-label="Financial dashboard">
    <form onSubmit={e => {
      e.preventDefault();
      const next = ticker.toUpperCase();
      if (next === symbol) void query.refetch();
      setSymbol(next); setTicker(next); setTone("All");
    }}>
      <label>Symbol <input required pattern="[a-zA-Z][a-zA-Z0-9.\-]{0,11}" maxLength={12}
        value={ticker} onChange={e => setTicker(e.target.value)} /></label>
      <button type="submit">Load symbol</button>
      <button type="button" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh</button>
      <label><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} /> Refresh every minute</label>
    </form>
    {query.isFetching && <p role="status">Updating {symbol}…</p>}
    {query.isError && <p role="alert">Update failed. {data && "Showing the previous snapshot."} Try Refresh.</p>}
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
              <details><summary>Daily prices ({points.length} of {quote.points.length})</summary>
                {points.map(([t,v]) => <p key={t}>{date(t)} · {v.toFixed(3)}</p>)}
              </details>
            </> : <p>Insufficient price history.</p>}
          </> : <p>Check the ticker or retry when the feed is available.</p>}
        </section>
        <section>
          <h2>News sentiment</h2>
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
            {s.probabilities && <small>{["Negative", "Neutral", "Positive"].map((label,i) =>
              label+" "+(100*s.probabilities![i]).toFixed(1)+"%").join(" · ")}</small>}
          </article>)}
        </section>
      </div>
    </>}
  </section>;
}
