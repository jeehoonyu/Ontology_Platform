import {useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {api} from "../api";
import {FinancialGraph} from "./FinancialGraph";

type Book={total:number;drawdown:number;turnover:number;volatility:number};
type Trial={scores:Record<string,{accuracy:number;balanced?:number;brier?:number;interval?:number[]|null}>;
  books:Record<string,Record<string,Book>>;n:number;regimes:Record<string,{dates:number;accuracy:number}>};
type Snapshot={version:string;source:string;first:string;last:string;issuers:number;
  results:Record<string,Record<string,Record<string,Trial>>>};
type Position={day:number;cutoff:number;trainEnd:number;model:string;state:string;score:number[];
  weights:Record<string,number>;count:number;symbol:string};
const pct=(n:number)=>(100*n).toFixed(2)+"%";
const date=(n:number)=>new Date(n*86400000).toISOString().split("T")[0];

export function Research({version,symbol="AAPL",mode="all"}:{version?:string;symbol?:string;mode?:string}){
  const [target,setTarget]=useState("Market relative");
  const [h,setH]=useState("20");
  const [cost,setCost]=useState("10");
  const [index,setIndex]=useState("-1");
  const [company,setCompany]=useState(symbol);
  const ticker=mode==="all"?company:symbol;
  const q=useQuery({queryKey:["research",version],retry:false,queryFn:()=>api<Snapshot>("/financial/research"+(version?"?version="+encodeURIComponent(version):""))});
  const data=q.data;
  const pos=useQuery({queryKey:["research-position",data?.version,ticker,h,target,index],retry:false,
    enabled:!!data&&mode!=="risk",queryFn:()=>api<Position>("/financial/research/position?"+new URLSearchParams({
      symbol:ticker,version:data!.version,target,horizon:h,index}))});
  if(!data)return q.isError?<p role="alert">Research snapshot unavailable. <button onClick={()=>void q.refetch()}>Retry research</button></p>:<p>Loading study…</p>;
  const variants=data.results[h][target];
  const trial=variants["Market indicators"];
  const row=pos.data;
  return <div role="region" aria-label="Relative forecast study">
    <p>{data.first} to {data.last} · {data.issuers} issuers · Research revision {data.version.slice(0,12)}</p>
    <div className="ws-row market-bar">
      <label>Prediction target<select value={target} onChange={e=>setTarget(e.target.value)}>
        {Object.keys(data.results[h]).map(k=><option key={k}>{k}</option>)}</select></label>
      <label>Holding sessions<select value={h} onChange={e=>{setH(e.target.value);setIndex("-1")}}>
        {["1","5","20"].map(k=><option key={k}>{k}</option>)}</select></label>
      {mode!=="position"&&<label>Execution cost (bps)<select value={cost} onChange={e=>setCost(e.target.value)}>
        {["0","10","25","50"].map(k=><option key={k}>{k}</option>)}</select></label>}
    </div>
    {mode!=="position"&&<>
      <p>Common window · Compounded return after costs · Cash earns zero. Scaled LightGBM reduces exposure when trailing market volatility exceeds 15%.</p>
      <div className="market-grid">{Object.entries(trial.books[cost]).map(([name,b])=><div key={name}>
        <h3>{name}</h3><strong>Net {pct(b.total)}</strong><p>Drawdown {pct(b.drawdown)} · Volatility {pct(b.volatility)} · Turnover {b.turnover.toFixed(1)}×</p>
      </div>)}</div>
      <details><summary>Feature and regime breakdown</summary>
        <p>{trial.n} matched forecasts · Directional accuracy</p>
        {["Price","Sector","Market indicators"].map(k=><p key={k}>{k} · Logistic {pct(variants[k].scores.Logistic.accuracy)} · LightGBM {pct(variants[k].scores.LightGBM.accuracy)}</p>)}
        {Object.entries(trial.regimes).map(([k,v])=><p key={k}>{k} · {v.dates} dates · LightGBM {pct(v.accuracy)}</p>)}
        {Object.entries(trial.scores).map(([k,v])=><p key={k}>{k} · {pct(v.accuracy)} {v.brier!=null&&<> · Brier {v.brier.toFixed(3)} · 95% accuracy difference vs momentum {v.interval?v.interval.map(pct).join(" to "):"insufficient dates"}</>}</p>)}
      </details>
    </>}
    {mode!=="risk"&&<>
      <h3>Position evidence</h3>
      {mode==="all"&&<label>Research ticker<input maxLength={5} value={company} onChange={e=>setCompany(e.target.value.toUpperCase())}/></label>}
      {pos.isError?<p role="alert">Position unavailable. PLD has no sector peer in this sample.</p>:row?<div>
        <label>Entry number<select value={index} onChange={e=>setIndex(e.target.value)}>
          <option value="-1">Latest</option>{Array.from({length:row.count},(_,i)=><option key={i} value={i}>{i+1}</option>)}</select></label>
        <p>{ticker} · Entry {date(row.day)} · {row.state}</p>
        <p>Feature cutoff {date(row.cutoff)} · Last training outcome {date(row.trainEnd)} · Model {row.model.slice(0,12)}</p>
        <p>Logistic {pct(row.score[4])} · LightGBM {pct(row.score[5])} probability of beating the selected target</p>
        {Object.entries(row.weights).map(([name,v])=><p key={name}>{name} weight · {pct(v)}</p>)}
        <small>Graph shows evidence recorded by the cutoff. Historical imports may be absent. EPS and news were excluded from these fits.</small>
        <FinancialGraph readOnly symbol={ticker} through={date(row.cutoff)}/>
      </div>:<p>Loading position…</p>}
    </>}
    <small>Retrospective fixed universe. Sector membership uses current classifications. Equal weight and SPY are uncapped benchmarks.</small>
  </div>;
}

export function ResearchPanel(){
  const [open,setOpen]=useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Relative forecasts and portfolio risk</summary>
    {open&&<Research/>}
  </details>;
}
