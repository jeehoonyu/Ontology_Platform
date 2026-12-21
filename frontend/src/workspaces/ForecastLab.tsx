import {ResearchPanel} from "./Research";
import {HistoryQuality} from "./HistoryQuality";
import {PortfolioStudy} from "./PortfolioStudy";
import study from "./factor-validation.json";
import {useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {api} from "../api";

type Metrics={n:number;accuracy:number;balanced:number|null;up:number|null;down:number|null;
  trades:number;opportunities:number;turnover:number;gross:number;brier?:number;interval?:number[]|null;
  calibration?:{n:number;predicted:number;actual:number}[]};
type Groups=Record<string,{n:number;accuracy:Record<string,number>}>;
type Summary={n:number;issuers:number;dates:number;first:string;last:string;baseline:string;
  models:Record<string,Metrics>;month:Groups;sector:Groups};
type Report={generated:number;sessions:number;missing:number;first:string;last:string;
  horizons:Record<string,{training:number;recorded:number;backfill:Summary;observed:Summary;all_prices:Metrics}>};
const pct=(v?:number|null)=>v==null?"—":(v*100).toFixed(2)+"%";

function FactorStudy(){
  const [h,setH]=useState<keyof typeof study.horizons>("5");
  const [cost,setCost]=useState(10);
  const sample=study.horizons[h];
  return <details>
    <summary>Factor comparison · Sector momentum, earnings and macro</summary>
    <section aria-label="Factor comparison">
      <p>Retrospective · {study.first} to {study.last} · {study.issuers} companies · {study.sessions} sessions</p>
      <p>Monthly fits use sector-relative momentum, EPS surprises, the 10-year Treasury yield and VIX.
        EPS available for {pct(study.epsCoverage)} of feature rows across {study.epsIssuers} companies.
        Missing estimates are flagged. Historical estimates may have been revised.</p>
      <div className="ws-row market-bar">
        <label>Factor horizon<select value={h} onChange={e=>setH(e.target.value as keyof typeof study.horizons)}>
          {Object.keys(study.horizons).map(k=><option key={k} value={k}>{k} trading {k==="1"?"session":"sessions"}</option>)}
        </select></label>
        <label>Factor cost per side (bps)<input type="number" min="0" max="500" value={cost}
          onChange={e=>setCost(Math.min(500,Math.max(0,Number(e.target.value))))}/></label>
      </div>
      <p>{sample.models.Momentum.n} matched forecasts · {sample.dates} entry dates · {sample.first} to {sample.last}</p>
      <div className="market-grid">
        {Object.entries(sample.models).map(([name,m])=><section key={name} aria-label={name+" comparison"}>
          <h3>{name}</h3>
          <p>Accuracy {pct(m.accuracy)} · Balanced {pct(m.balanced)}</p>
          <p>Gross {pct(m.gross)} · <strong>Net {pct(m.gross-cost*m.turnover/10000)}</strong></p>
          <small>{m.trades} trades / {m.opportunities} opportunities</small>
        </section>)}
      </div>
      <p>Average per nonoverlapping opportunity including cash. Entry and exit costs apply. No compounding or dividends. Research snapshot only.</p>
    </section>
  </details>;
}

function Results(){
  const [h,setH]=useState("5");
  const [mode,setMode]=useState<"backfill"|"observed">("backfill");
  const [cost,setCost]=useState(10);
  const [group,setGroup]=useState<"month"|"sector">("month");
  const query=useQuery({queryKey:["phase4-report"],queryFn:()=>api<{report:Report|null}>("/financial/forecasts"),retry:false,refetchInterval:60000});
  const report=query.data?.report;
  if(query.isError)return <p role="alert">Forecast report unavailable. <button onClick={()=>void query.refetch()}>Retry report</button></p>;
  if(!report)return <p>{query.isLoading?"Loading validation…":"No training report available."}</p>;
  const run=report.horizons[h];
  const results=run[mode];
  return <section aria-label="Forecast validation">
    <p>Research only · All tracked companies · {report.first} to {report.last} · {report.sessions} sessions · {report.missing} missing closes</p>
    <div className="ws-row market-bar">
      <label>Forecast horizon<select value={h} onChange={e=>setH(e.target.value)}>
        {["1","5","20"].map(v=><option key={v} value={v}>{v} trading {v==="1"?"session":"sessions"}</option>)}
      </select></label>
      <label>Evaluation sample<select value={mode} onChange={e=>setMode(e.target.value==="observed"?"observed":"backfill")}>
        <option value="backfill">Retrospective</option><option value="observed">Recorded in advance</option>
      </select></label>
      <label>Cost per side (bps)<input type="number" min="0" max="500" value={cost}
        onChange={e=>setCost(Math.min(500,Math.max(0,Number(e.target.value))))}/></label>
    </div>
    <p>{run.recorded} recorded in advance · {run.observed.n} settled · {run.training??0} training examples in latest fit</p>
    {mode==="backfill"&&<p>Historical search may include unavailable or revised news. Separate from prospective results.</p>}
    {!results.n?<p>No settled forecasts in this sample.</p>:<>
      <p>{results.n} matched forecasts · {results.issuers} issuers · {results.dates} entry dates · {results.first} to {results.last}</p>
      <div className="market-grid">
        {Object.entries(results.models).map(([name,m])=><section key={name} aria-label={name+" results"}>
          <h3>{name}</h3>
          <p>Accuracy {pct(m.accuracy)} · Balanced {pct(m.balanced)}</p>
          <p>Gross {pct(m.gross)} · <strong>Net {pct(m.gross-cost*m.turnover/10000)}</strong></p>
          <small>{m.trades} trades / {m.opportunities} opportunities · Turnover {m.turnover.toFixed(2)}×</small>
          <details><summary>Model diagnostics</summary>
            <p>Up recall {pct(m.up)} · Down recall {pct(m.down)}</p>
            {m.brier!=null&&<>
              <p>Brier score {m.brier.toFixed(3)}</p>
              <p>{m.interval?"95% accuracy difference vs "+results.baseline+" in percentage points: "+m.interval.map(x=>(x*100).toFixed(2)).join(" to "):"Too few date blocks for a confidence interval."}</p>
              {m.calibration?.map((b,i)=><p key={i}>{b.n} predictions · Mean probability {pct(b.predicted)} · Actual up {pct(b.actual)}</p>)}
            </>}
          </details>
        </section>)}
      </div>
      <p>Average return per nonoverlapping opportunity per issuer, including cash. Long on an up forecast, otherwise cash. Costs apply to both entry and exit. No dividends or compounding.</p>
      {mode==="backfill"&&run.all_prices.n>0&&<p>Momentum including days without news · {pct(run.all_prices.accuracy)} on {run.all_prices.n} observations</p>}
      <details><summary>Accuracy breakdown</summary>
        <label>Group results<select value={group} onChange={e=>setGroup(e.target.value==="month"?"month":"sector")}>
          <option value="month">Month</option><option value="sector">Sector</option>
        </select></label>
        {Object.entries(results[group]).map(([k,v])=><p key={k}><strong>{k} · {v.n}</strong><br/>{Object.entries(v.accuracy).map(([label,n])=>label+" "+pct(n)).join(" · ")}</p>)}
      </details>
    </>}
    <small>Generated {new Date(report.generated*1000).toLocaleString()} · Review threshold of 1,000 settled forecasts and 60 dates per horizon. No model promoted.</small>
  </section>;
}

export function ForecastLab(){
  const [open,setOpen]=useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Forecast validation · LightGBM and logistic regression</summary>
    {open&&<><ResearchPanel/><HistoryQuality/><PortfolioStudy/><FactorStudy/><Results/></>}
  </details>;
}
