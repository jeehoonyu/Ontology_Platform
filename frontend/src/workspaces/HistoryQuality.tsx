import {useState} from "react";
import {useQuery} from "@tanstack/react-query";
import {api} from "../api";

type Coverage={eligible:number;verified:number;fresh:number;days:number;sector:string};
type Quality={first:string;last:string;sessions:number;version:string;cohort:string[];quarantined:number;
  discrepancies:Record<string,number>;years:Record<string,Record<string,Coverage>>;
  pilot:Record<string,{rows:number;reason:string}>;
  studies:Record<string,Record<string,Record<string,number>>>};

function Report(){
  const [year,setYear]=useState("");
  const [sector,setSector]=useState("");
  const [symbol,setSymbol]=useState("");
  const [h,setH]=useState("20");
  const [study,setStudy]=useState("full");
  const query=useQuery({queryKey:["history-quality"],queryFn:()=>api<{report:Quality|null}>("/financial/history-quality"),retry:false});
  const data=query.data?.report;
  if(query.isError)return <p role="alert">Historical report unavailable. <button onClick={()=>void query.refetch()}>Retry verification</button></p>;
  if(!data)return <p>{query.isLoading?"Verifying history…":"No historical dataset published."}</p>;
  const years=Object.keys(data.years);
  const entries=Object.entries(data.years[year||years.at(-1)!]);
  const filtered=entries.filter(([s,r])=>(!sector||sector===r.sector)&&(!symbol||s===symbol));
  const sum=(k:"eligible"|"verified"|"fresh"|"days")=>filtered.reduce((n,[,r])=>n+r[k],0);
  return <div role="region" aria-label="Historical data quality">
    <p>{data.sessions} exchange sessions · {data.first} to {data.last} · Fixed universe · Snapshot {data.version.slice(0,12)}</p>
    <p>Closing prices differing by over 0.5% across sources · {Object.entries(data.discrepancies).map(([s,n])=>s+" "+n).join(" · ")||"None"}</p>
    <h3>Earnings coverage</h3>
    <div className="ws-row market-bar">
      <label>Coverage year<select value={year||years.at(-1)} onChange={e=>setYear(e.target.value)}>{years.map(y=><option key={y}>{y}</option>)}</select></label>
      <label>Coverage sector<select value={sector} onChange={e=>{setSector(e.target.value);setSymbol("")}}>
        <option value="">All sectors</option>{[...new Set(entries.map(([,r])=>r.sector))].sort().map(s=><option key={s}>{s}</option>)}
      </select></label>
      <label>Coverage company<select value={symbol} onChange={e=>setSymbol(e.target.value)}>
        <option value="">All companies</option>{entries.filter(([,r])=>!sector||r.sector===sector).map(([s])=><option key={s}>{s}</option>)}
      </select></label>
    </div>
    <p>{sum("verified")} of {sum("eligible")} completed issuer-quarters verified · {(100*sum("fresh")/sum("days")).toFixed(2)}% of daily rows have a retrospective EPS report within 90 days.</p>
    <details><summary>Consensus pilot · {Object.keys(data.pilot).length} companies</summary>
      {Object.entries(data.pilot).map(([s,v])=><p key={s}>{s} · {v.rows} reports · {v.reason}</p>)}
      <p>{data.quarantined} excluded vintage records</p>
    </details>
    <h3>Historical comparison</h3>
    <p>Coverage filters above do not change the fitted portfolios. All results are exploratory. Historical estimates may be revised.</p>
    <div className="ws-row market-bar">
      <label>Research universe<select value={study} onChange={e=>setStudy(e.target.value)}>
        <option value="full">All companies without EPS</option>
        <option value="restricted">Cohort with retrospective EPS</option>
        <option value="control">Same cohort without EPS</option>
      </select></label>
      <label>Research horizon<select value={h} onChange={e=>setH(e.target.value)}>{["1","5","20"].map(k=><option key={k} value={k}>{k} sessions</option>)}</select></label>
    </div>
    {study!=="full"&&<p>Selected on historical availability · {data.cohort.join(", ")}. Position limits can leave substantial cash.</p>}
    <p>Cumulative return using adjusted closes and 10 bps per side. Trading starts after 280 sessions and ends on the last complete holding period.</p>
    {Object.entries(data.studies[study][h]).map(([name,v])=><p key={name}>{name} · <strong>{(100*v).toFixed(2)}%</strong></p>)}
  </div>;
}

export function HistoryQuality(){
  const [open,setOpen]=useState(false);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>Historical data quality and matched studies</summary>
    {open&&<Report/>}
  </details>;
}
