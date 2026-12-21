import {Research} from "./Research";
import { lazy, Suspense, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { ArtifactNodeData } from "../api/artifactApi";

const Graph=lazy(()=>import("./FinancialGraph").then(m=>({default:m.FinancialGraph})));
type Point=[number,number];
type Market={
  issuer:string; prices:Point[]; sentiment:Point[]; news:number;
  stories:{title:string;url:string;published:number;seen:number;score:number|null}[];
  comparison:{hits:Record<string,number>;folds:{time:number}[]};
};
type Filters={symbol:string;days:number;timing:string;end:string};
const initial:Filters={symbol:"AAPL",days:90,timing:"seen",end:""};
const date=(seconds:number)=>new Date(seconds*1000).toISOString().split("T")[0];

export function useMarketFilters(){
  const [filters,set]=useState<Filters>(()=>{
    const params=new URLSearchParams(location.search);
    const ticker=params.get("ticker")||"";
    const end=params.get("through")||"";
    return {symbol:/^[A-Z][A-Z0-9.-]{0,11}$/.test(ticker)?ticker:"AAPL",
      days:[7,30,90,365].includes(Number(params.get("window")))?Number(params.get("window")):90,
      timing:params.get("timing")==="published"?"published":"seen",
      end:/^\d{4}-\d\d-\d\d$/.test(end)&&Number.isFinite(Date.parse(end))?end:""};
  });
  function update(patch:Partial<Filters>){
    const next={...filters,...patch};
    set(next);
    const url=new URL(location.href);
    for(const [k,v] of Object.entries({ticker:next.symbol,window:String(next.days),timing:next.timing,through:next.end})){
      if(v)url.searchParams.set(k,v);else url.searchParams.delete(k);
    }
    history.replaceState(history.state,"",url);
  }
  return {filters,update};
}

export function Ticker({value,change,label,linked=false}:{value:string;change:(s:string)=>void;label:string;linked?:boolean}){
  const companies=useQuery({queryKey:["market-coverage"],queryFn:()=>api<{universe:Record<string,{issuer:string}>}>("/financial/coverage"),retry:false});
  return <label>{label}<select aria-label={label} value={value} onChange={e=>change(e.target.value)}>
    {linked && <option value="">Follow dashboard</option>}
    {value&&!companies.data?.universe[value]&&<option>{value}</option>}
    {Object.entries(companies.data?.universe??{}).map(([s,row])=><option key={s} value={s}>{s} · {row.issuer}</option>)}
  </select></label>;
}

export function MarketBar({filters:f,update}:ReturnType<typeof useMarketFilters>){
  return <div className="ws-row market-bar">
    <Ticker label="Dashboard company" value={f.symbol} change={symbol=>update({symbol})}/>
    <label>History window<select value={f.days} onChange={e=>update({days:Number(e.target.value)})}>
      {[7,30,90,365].map(n=><option key={n} value={n}>{n} days</option>)}
    </select></label>
    <label>Data timing<select value={f.timing} onChange={e=>update({timing:e.target.value})}>
      <option value="seen">First observed</option><option value="published">Publication time (backfill)</option>
    </select></label>
    <label>Through UTC<input type="date" value={f.end} max={date(Date.now()/1000)} onChange={e=>update({end:e.target.value})}/></label>
    <button onClick={()=>update(initial)}>Reset filters</button>
  </div>;
}

function Series({points,tone,select}:{points:Point[];tone:boolean;select:(d:string)=>void}){
  if(!points.length)return <p>No observations in this window.</p>;
  const values=points.map(p=>p[1]);
  const low=tone?-1:Math.min(...values),high=tone?1:Math.max(...values);
  const first=points[0][0],last=points.at(-1)!;
  const coords=points.map(([d,v])=>[8+384*(d-first)/(last[0]-first||1),high===low?70:130-120*(v-low)/(high-low)]);
  return <>
    <p><strong>{last[1].toFixed(2)} {tone?"mean score":"USD"}</strong> · {date(last[0]*86400)}</p>
    <svg viewBox="0 0 400 140" role="img" aria-label={tone?"Daily sentiment":"Closing prices"} style={{width:"100%",maxHeight:165}}>
      {[10,70,130].map(y=><path key={y} d={"M0 "+y+" H400"} stroke="var(--border-subtle-cool)"/>)}
      <polyline points={coords.map(c=>c.join(",")).join(" ")} fill="none" stroke="var(--palette-blue-2)" strokeWidth={2}/>
      {coords.map(([x,y],i)=><circle key={points[i][0]} cx={x} cy={y} r={3} fill="var(--palette-blue-2)" onClick={()=>select(date(points[i][0]*86400))}>
        <title>{date(points[i][0]*86400)} · {values[i].toFixed(2)}</title></circle>)}
    </svg>
    <label>Inspect through<select value="" onChange={e=>select(e.target.value)}>
      <option value="" disabled>Choose a session</option>
      {[...points].reverse().map(([d,v])=><option key={d} value={date(d*86400)}>{date(d*86400)} · {v.toFixed(2)}</option>)}
    </select></label>
  </>;
}

export function MarketCard({data,filters:f,update}:{data:ArtifactNodeData}&ReturnType<typeof useMarketFilters>){
  const symbol=String(data.marketSymbol||f.symbol);
  const [page,setPage]=useState(0);
  const kind=data.marketKind;
  const end=f.end?Date.parse(f.end+"T23:59:59Z")/1000:undefined;
  const query=useQuery({queryKey:["workshop-market",symbol,f.days,f.timing,end,page],
    queryFn:()=>api<Market>("/financial/workshop?"+new URLSearchParams({symbol,days:String(f.days),timing:f.timing,page:String(page),...(end?{end:String(end)}:{})})),
    enabled:kind!=="graph"&&kind!=="position"&&kind!=="risk",retry:false,staleTime:30000});
  if(kind==="position"||kind==="risk")return <div className="market-widget"><Research mode={kind} symbol={symbol} version={String(data.researchVersion)}/></div>;
  const r=query.data;
  const total=r?.comparison.folds.length??0;
  return <div className="market-widget">
    <small>{symbol} · {data.marketSymbol?"Pinned":"Linked"} · {kind==="graph"?"Evidence as of "+(f.end||"now"):f.days+" days · "+(f.timing==="seen"?"First observed":"Retrospective")}</small>
    {kind==="graph"?<Suspense fallback="Opening graph…"><Graph symbol={symbol} readOnly through={f.end}/></Suspense>:
      query.isError?<p role="alert">{/^40[13]/.test(query.error.message)?"Access denied.":"Archive unavailable."} <button onClick={()=>void query.refetch()}>Retry widget</button></p>:
      !r?<p>Reading saved history…</p>:
      kind==="coverage"?<><h3>{r.issuer}</h3><p>{r.prices.length} closes · {r.news} news records</p><p>{r.sentiment.length} scored days · {total} matched forecasts</p></>:
      kind==="forecast"?total?<>{Object.entries(r.comparison.hits).map(([name,hits])=><p key={name}>{name} · {hits}/{total} · {(100*hits/total).toFixed(1)}%</p>)}<small>Directional accuracy for {symbol} on matched dates only.</small></>:<p>Insufficient settled outcomes for {symbol}.</p>:
      kind==="news"?<>
        <div className="ws-row"><button disabled={!page} onClick={()=>setPage(page-1)}>Newer</button>
          {r.news} stories · Page {page+1}<button disabled={(page+1)*10>=r.news} onClick={()=>setPage(page+1)}>Older</button></div>
        {r.stories.map(s=><p key={s.title}><a target="_blank" rel="noopener noreferrer" href={s.url}>{s.title}</a><br/>
          {date(f.timing==="seen"?s.seen:s.published)} · {s.score?.toFixed(2)??"Unscored"}</p>)}
      </>:<Series points={kind==="price"?r.prices:r.sentiment} tone={kind==="sentiment"} select={end=>update({end})}/>}
  </div>;
}
